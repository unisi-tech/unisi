# Copyright © 2024 UNISI Tech. All rights reserved.
import functools, threading, weakref

# Who changes rows, reads a portion of them or forms a message with them holds it for all of that: background work changes rows in
# a thread, and a page has to get the changes in the order they were made, and a portion with those it was told of before (page.py).
rows_lock = threading.RLock()


def locked(method):
    @functools.wraps(method)
    def with_lock(*args, **kwargs):
        with rows_lock:
            return method(*args, **kwargs)
    return with_lock


def at_iter(iterable, times):
    """Return element at position *times* in *iterable*, or raise IndexError."""
    for i, val in enumerate(iterable):
        if i == times:
            return val
    raise IndexError(f"Iterator has no element at index {times}")


class Row(list):
    """A row of a Dblist: a cell assigned to it goes to the DB, `rows[0][1] = 'x'`. Like any list otherwise; a copy of it is a
    plain one."""
    __slots__ = '_rows', '_number'

    def __init__(self, cells, rows, number):
        super().__init__(cells)
        self._rows, self._number = rows, number

    @locked
    def __setitem__(self, cell, value):
        rows = self._rows
        number = rows.place(rows.id_of(self), self[-1], self._number)       # those above it may have been deleted since
        if number is None:
            raise ValueError(f"The row {list(self)} is not in the table any more")
        if isinstance(cell, slice):
            row = list(self)
            row[cell] = value
            rows[number] = row
        else:
            rows.update_cell(number, range(len(self))[cell], value)
        self._number = number
        super().__setitem__(slice(None), rows.row(number))

    def __reduce__(self):
        return list, (list(self),)


class Dblist:
    """
    Lazy paginated proxy-list backed by a Dbtable.

    Data is stored in *chunks* of `limit` rows keyed by their start offset
    (delta_list).  When `cache` is supplied the object is a selection of the
    rows (the found ones, those linked to a row of another table): it has them
    all in memory, under numbers of its own, and what is changed through it is
    changed in the table: in its list, Dbtable.list.

    The list tells of each change of its rows those who show it (viewers): the
    tables on the pages (page.py). *index* is the number of the row at the time.
    The methods of the Dbtable that change rows by their IDs go this way too.

    Design invariant
    ────────────────
    All DB operations that require a primary key (delete_row, assign_row)
    receive the actual DB row ID taken from the row itself (id_of).  The list
    index (offset) is *never* passed to the DB layer directly — doing so would
    silently corrupt data once gaps appear in the ID sequence after deletions.

    Changes vs. original
    ────────────────────
    1.  __iter__ is now a generator so nested loops are fully independent.
    2.  __getitem__ / __setitem__ / __delitem__ support slices and negative
        indices.
    3.  __delitem__ extracts the row ID from the row data and passes that to
        dbtable.delete_row(); the offset is never sent to the DB.
    4.  __setitem__ asserts that the caller is not silently replacing a row's
        ID, which would corrupt the DB.
    5.  remove() correctly looks up the list index by the ID of the row.
    6.  extend() persists the updated length back through dbtable.length.
    7.  cache-mode __setitem__ raises TypeError (read-only by contract).
    """

    def __init__(self, dbtable, init_list=None, cache=None):
        self.cache = cache
        self.dbtable = dbtable          # assigned before self.limit is read
        self.limit = dbtable.limit

        if cache is not None:
            init_list = cache[: self.limit]
        elif init_list is None:
            raise AttributeError("init_list or cache has to be assigned!")

        self.delta_list = {0: init_list}
        # Snapshot of dbtable._version as of the last time we know our
        # delta_list correctly reflects the DB. A change that this list
        # knows of adds one to it, as it does to the version there: the
        # chunks are put right by hand then, and stay good, or are dropped.
        # What it does not know of _sync_cache() finds out by that.
        self._synced_version = dbtable._version
        self.viewers = set()
        self.units = weakref.WeakSet()      # the tables with these rows, of all sessions, on any screen (Table.__setattr__)

    # ------------------------------------------------------------------ #
    #  Serialisation helpers                                               #
    # ------------------------------------------------------------------ #

    def get_delta_0(self):
        """The first portion of the rows: with it a table goes to a page. Read like any other: a cell edited beyond it
        drops the portions that were read (_sync_cache), this one too."""
        return self.get_delta_chunk(0)[1] or []

    @locked
    def __getstate__(self):
        return dict(length=len(self), limit=self.limit, data=self.get_delta_0())

    def __str__(self):
        return str(self.__getstate__())

    # ------------------------------------------------------------------ #
    #  Those who show the rows                                             #
    # ------------------------------------------------------------------ #

    def tell(self, update, index, key=None, cell=None, **more):
        """A row has changed (its last cell is *key*, what has changed in it is *cell*) or several have (no key) -> the change."""
        change = dict(type="action", update=update, index=index, **more)
        if update == "delete":
            change["key"] = key     # (the other changes have the row)
        for viewer in list(self.viewers):
            viewer.tell(change, key, cell)
        return change

    def move(self, index=None, by=-1):
        """The row is not there any more (the rows, if it is a list), or none is, or there is a new one before it (by=1): what is selected
        in the tables is by number."""
        for unit in list(self.units):
            if unit.rows is self:
                unit.move_selected(index, by)

    def lose(self):
        """The rows are others now, and which of them nobody can tell: those who show them get them all."""
        for viewer in list(self.viewers):
            viewer.lose()

    @property
    def watched(self):
        """Somebody shows the rows or has selected some of them: the numbers of those that go are needed."""
        return bool(self.viewers) or any(unit.rows is self and unit.value not in (None, []) for unit in list(self.units))

    # ------------------------------------------------------------------ #
    #  What the Dbtable changes by itself, by the ID of a row              #
    # ------------------------------------------------------------------ #

    def past(self):
        """The rows are not those that were read: they are read again when they are needed."""
        if self.dbtable._version != self._synced_version + 1:
            self.lose()             # that was not the only change
        self.delta_list = {}
        self._synced_version = self.dbtable._version

    def written(self, row_id):
        """The row with this ID has other values."""
        self.past()
        if self.viewers and (row := self.dbtable.read_row(row_id)):
            self.tell("update", self.dbtable.index_of_id(row[-1]), row[-1], data=row)

    def deleted(self, places):
        """The rows are deleted. *places*: the number each of them had and its ID, in their order."""
        self.past()
        self.move([index for index, _ in places])
        for index, row_id in reversed(places):
            self.tell("delete", index, row_id)

    def between(self, ids):
        """New rows are not the last ones: they came with IDs of their own, or others were added while they were being written."""
        self.delta_list = {}
        if self.watched:
            for index, _ in self.dbtable.places_of(ids):
                self.move(index, 1)
            self.lose()

    # ------------------------------------------------------------------ #
    #  Iteration                                                           #
    # ------------------------------------------------------------------ #

    def __iter__(self):
        """
        Generator iterator — every call produces a *new* generator object,
        so nested loops (for i in lst: for j in lst: ...) and concurrent
        reads are fully independent.
        """
        for i in range(len(self)):
            yield self[i]

    def __len__(self):
        return len(self.cache) if self.cache is not None else self.dbtable.length

    # ------------------------------------------------------------------ #
    #  Chunk management                                                    #
    # ------------------------------------------------------------------ #

    def _sync_cache(self) -> None:
        """
        If the rows of dbtable have changed and this Dblist does not know
        how (a column was added, or many rows are being written), our cached
        chunks may be stale, short, or misaligned with true DB offsets.
        Detect that via dbtable's version counter and drop the cache so it
        lazily re-fetches on demand.

        No-op in cache-mode: those Dblists are point-in-time snapshots (e.g.
        search results) that never track a live dbtable to begin with.

        Called from every entry point that reads *or* decides how to patch
        delta_list (get_delta_chunk, append, extend) — checking only inside
        get_delta_chunk is not enough, because append()/extend() inspect
        delta_list directly (to decide whether a chunk is already cached)
        before ever calling get_delta_chunk themselves.
        """
        if self.cache is None and self.dbtable._version != self._synced_version:
            self.delta_list = {}
            self._synced_version = self.dbtable._version
            self.lose()

    @locked
    def get_delta_chunk(self, index: int) -> tuple[int, list]:
        """Return (chunk_start_offset, chunk_list) for the row at *index*.

        Negative indices are normalised before the chunk calculation so that
        ``-1 // limit`` does not produce a negative chunk key. A non-int
        index (e.g. a client sending `null` over the wire -- see
        tables.get_chunk, which is the normal caller and already rejects
        this itself) is treated the same as an out-of-range one rather than
        raising, since arithmetic below assumes a real int.
        """
        if not isinstance(index, int) or isinstance(index, bool):
            return -1, None
        if index < 0:
            index = len(self) + index
        if index < 0 or index >= len(self):
            return -1, None

        delta_start = (index // self.limit) * self.limit

        if self.cache is not None:
            return delta_start, self.cache[delta_start: delta_start + self.limit]

        self._sync_cache()

        lst = self.delta_list.get(delta_start)
        if lst is None or (index - delta_start) >= len(lst):
            # Cache miss, or a cached-but-too-short chunk that can't
            # actually satisfy this index (defensive fallback for the same
            # kind of staleness _sync_cache() guards against above). Not
            # more rows than there are here: another thread may be writing
            # new ones (add_rows), and the DB may refuse them yet.
            # After the last row of the portion before it, if that is here: an OFFSET is counted row by row, and who goes through
            # a big table (a handler does, through the selected rows) would wait for the square of its length.
            before = self.delta_list.get(delta_start - self.limit, ())
            start = dict(after=before[-1][-1]) if len(before) == self.limit else dict(skip=delta_start)
            lst = self.dbtable.read_rows(**start, limit=min(self.limit, len(self) - delta_start))
            self.delta_list[delta_start] = lst
        return delta_start, lst

    @locked
    def reset(self, rows: list, length: int) -> None:
        """Begin anew with *rows*, the first portion just read from the DB, which has *length* of them."""
        if length != self.dbtable.length or rows != self.delta_list.get(0, rows):
            self.lose()
        self.dbtable.length = length
        self.delta_list = {0: rows}
        self._synced_version = self.dbtable._version

    def clean_cache_from(self, delta_start: int):
        """Evict all cached chunks whose start offset is >= *delta_start*."""
        self.delta_list = {k: v for k, v in self.delta_list.items() if k < delta_start}

    def id_of(self, row):
        """The DB ID of a row: it goes after the fields. Not always the last cell: a row of a selection may end with the
        ID of its link (calc_linked_rows) or with the distance (search_within_radius)."""
        return row[min(len(self.dbtable.table_fields), len(row) - 1)]

    @locked
    def place(self, row_id=None, last=None, near=None):
        """Where a row is in the list now, None if it is not there. It is told by its ID, by its last cell -- what a page
        knows it by -- or by both: a selection may have one row twice, by two links, and two rows at the same distance.
        *near*: the number it had, most often it is still there."""
        def same(row):
            return (row_id is None or self.id_of(row) == row_id) and (last is None or row[-1] == last)

        there = near is not None and 0 <= near < len(self)
        if row_id is None and last is None:     # which row had the number nobody knows
            return near if there else None
        if there and same(self.row(near)):
            return near
        if self.cache is None:
            index = self.dbtable.index_of_id(last if row_id is None else row_id)
            return index if index < len(self) and same(self.row(index)) else None
        places = [i for i, row in enumerate(self.cache) if same(row)]
        return places[0] if places and (row_id is not None or len(places) == 1) else None

    # ------------------------------------------------------------------ #
    #  Element access                                                      #
    # ------------------------------------------------------------------ #

    def __getitem__(self, index):
        """Support positive/negative integers and slices."""
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        return Row(self.row(index), self, index if index >= 0 else index + len(self))

    @locked
    def row(self, index: int) -> list:
        """The row itself, as it is kept here: what is assigned to it does not go to the DB."""
        if self.cache is not None:
            return self.cache[index]
        delta_start, chunk = self.get_delta_chunk(index)
        if chunk is None:
            raise IndexError(f"Dblist index {index} out of range (length={len(self)})")
        if index < 0:
            index = len(self) + index
        return chunk[index - delta_start]

    @locked
    def __setitem__(self, index, value: list):
        """
        Replace a row in the DB and the local cache.

        Guards:
        - Slices are not supported (raise NotImplementedError).
        - Cache-mode is read-only (raise TypeError).
        - Changing the row ID is forbidden (raise ValueError).  Silently
          allowing it would update the wrong row in the database.
        """
        if isinstance(index, slice):
            raise NotImplementedError("Slice assignment is not supported.")
        if self.cache is not None:
            raise TypeError(
                "Dblist in cache-mode is read-only; use update_cell() instead."
            )
        row = self.row(index)
        if value[-1] != row[-1]:
            raise ValueError(
                f"Cannot change row ID: existing={row[-1]}, new={value[-1]}. "
                "Changing the primary key would corrupt the database."
            )
        self._stored(index, row, self.dbtable._assign_row(value))

    def _stored(self, index, row, done, cell=None):
        """*row* has been written to the DB, all of it or the *cell*: here it stands as it is stored there, the type a column
        is declared with makes a number of a text or leaves it -> the change that was told."""
        if not done:
            raise ValueError(f"The database has not taken what was written to the row {index}")
        self._synced_version += 1
        row[:] = self.dbtable.read_row(row[-1]) or row
        return self.tell("update", index if index >= 0 else index + len(self), row[-1], cell, data=list(row))

    # ------------------------------------------------------------------ #
    #  Deletion                                                            #
    # ------------------------------------------------------------------ #

    @locked
    def __delitem__(self, index):
        """
        Delete by positive/negative integer or slice, or by several numbers: `del rows[[0, 2, 5]]`. Several go in one statement,
        all of them or none: a commit for each took 5 - 10 ms, and all the pages waited.

        Critical fix: the DB receives the actual primary key of the row
        (id_of), never the list offset.  Using the offset would silently
        delete the wrong row once the ID sequence has gaps.
        """
        if isinstance(index, slice) or hasattr(index, "__iter__"):
            numbers = range(len(self))
            numbers = sorted(numbers[index] if isinstance(index, slice) else {numbers[i] for i in index})
            if len(numbers) > 1:
                self._delete_several(numbers)
            elif numbers:
                del self[numbers[0]]
            return

        row = self.row(index)
        if index < 0:
            index = len(self) + index
        if self.cache is not None:      # from the table by its place there, unless another user has deleted it already
            place = self.dbtable.list.place(self.id_of(row))
            if place is not None:
                del self.dbtable.list[place]
            del self.cache[index]
            self.move(index)
            self.tell("delete", index, row[-1])
            return

        delta_start, chunk = self.get_delta_chunk(index)
        local_idx = index - delta_start
        row_id = self.id_of(row)                    # ← actual DB primary key
        if not self.dbtable._delete_rows([row_id]):  # ← pass ID, not offset!
            raise ValueError(f"The database has not deleted the row {index}: rows of another table may refer to it")
        self._synced_version += 1

        del chunk[local_idx]

        limit = self.limit
        next_delta_start = delta_start + limit
        if len(chunk) == limit - 1:
            # Chunk was fully filled; borrow first row from the next chunk -- from the DB, if that one has not been read.
            next_chunk = self.delta_list.get(next_delta_start)
            chunk.extend(next_chunk[:1] if next_chunk else
                         self.dbtable.read_rows(limit=1, after=chunk[-1][-1] if chunk else row_id))
            # Chunks beyond the modified one have stale offsets — evict them.
            self.clean_cache_from(next_delta_start)
        self.move(index)
        self.tell("delete", index, row_id)

    def _delete_several(self, numbers):
        """The rows with these numbers, which go in their order."""
        table, rows = self.dbtable, [self.row(number) for number in numbers]
        ids = [self.id_of(row) for row in rows]
        # (through a selection: from the table, and another user may have deleted some of them there already)
        if not (table._delete_rows(ids) if self.cache is None else table.delete_rows(ids)):
            raise ValueError("The database has not deleted the rows: those of another table may refer to them")
        if self.cache is None:
            self.deleted([*zip(numbers, ids)])
            return
        for number in reversed(numbers):
            del self.cache[number]
        self.move(numbers)
        for number, row in zip(reversed(numbers), reversed(rows)):
            self.tell("delete", number, row[-1])

    # ------------------------------------------------------------------ #
    #  Cell-level update (graph / relation support)                        #
    # ------------------------------------------------------------------ #

    @property
    def relation(self):
        """The link of the rows, tables.py sets it: (the other table, the fields of the link, its table in the DB). That of the
        linked rows is their own: on another screen the same table may be linked to another one."""
        return getattr(self, "link", None) or self.dbtable.list.link

    def index2node_relation(self, cell_index: int):
        """Map a column index to ``(is_node_field, field_name)``."""
        table_fields = self.dbtable.table_fields
        delta = cell_index - len(table_fields)
        if delta < 0:
            return True, at_iter(iter(table_fields), cell_index)
        if delta == 0:
            raise IndexError(f"Cell {cell_index} is the ID of the row: it does not change")
        delta -= 1  # skip the implicit ID field
        return False, at_iter(iter(self.relation[1]), delta)

    @locked
    def update_cell(self, delta: int, cell: int, value, id=None) -> dict | None:
        """
        Update a single cell in the DB and the local cache.
        Returns the change, or None for cache-mode lists.
        *id* comes with the message of the client, which puts the number of
        the row there. Whose the cell is the row itself tells: a linked one
        ends with the ID of its link.
        The list keeps what the DB has stored, not *value* itself.
        """
        in_node, field = self.index2node_relation(cell)
        row, db = self.row(delta), self.dbtable.db
        if cell >= len(row):
            raise IndexError(f"Row {delta} has no cell {cell}: the fields of a link are in the linked rows only")
        row_id = self.id_of(row)
        if self.cache is None:
            return self._stored(delta, row, db._update_row(self.dbtable.id, row_id, {field: value}), cell)

        if in_node:
            whole = self.dbtable.list
            place = whole.place(row_id)
            if place is None:
                raise ValueError(f"Row with ID {row_id} is not in the table any more")
            whole.update_cell(place, cell, value)
            stored = whole.row(place)[cell]
        else:
            link_table = self.relation[2]
            if not db._update_row(link_table, row[-1], {field: value}):
                raise ValueError(f"The database has not taken what was written to the row {delta}")
            stored = db.read_cell(link_table, row[-1], field)
        for index, same in enumerate(self.cache):       # a row with two links is here twice
            if same is row or in_node and self.id_of(same) == row_id:
                same[cell] = stored
                self.tell("update", index, same[-1], cell, data=list(same))
        return None

    # ------------------------------------------------------------------ #
    #  Append / extend                                                     #
    # ------------------------------------------------------------------ #

    @locked
    def append(self, arr):
        """Append a row; return the stored row (including its new DB ID),
        or None if the insert failed (e.g. a DB/constraint error)."""
        if self.cache is not None:      # the last one here as well
            row = self.dbtable.list.append(arr)
            if row is not None:
                self.cache.append(row)
                self.tell("add", len(self) - 1, row[-1], data=list(row))
            return row

        # Snapshot *before* inserting: was this chunk already resident in
        # our cache? If it wasn't, don't fabricate it below — a later read
        # reaching this offset for the first time will do a fresh DB fetch
        # via get_delta_chunk() that *already* includes the row we're about
        # to insert (the insert commits immediately), so appending it here
        # too would duplicate it. Only chunks we already know the full
        # contents of are safe to patch by hand.
        index = len(self)
        delta_start = (index // self.limit) * self.limit
        self._sync_cache()
        chunk_was_cached = delta_start in self.delta_list

        row = self.dbtable._append_row(arr)
        if row is None:
            return None  # insert failed: nothing to add to cache or UI
        self._synced_version += 1
        if self.dbtable.index_of_id(row[-1]) != index:
            self.between([row[-1]])
            return row
        if chunk_was_cached:
            self.delta_list[delta_start].append(row)
        self.tell("add", index, row[-1], data=list(row))
        return list(row)

    def extend(self, rows):
        """
        Bulk-append rows; tell a single change, it is returned.
        """
        if self.cache is None:
            return self.add_rows(rows)[1]
        rows, change = self.dbtable.list.add_rows(rows)
        if rows:
            with rows_lock:
                self.cache.extend(rows)
                self.tell("updates", 0, data=self.cache[: self.limit], length=len(self))
        return change

    def add_rows(self, rows):
        """Bulk-append rows -> those that were stored, the change that was told. They are not written under the lock: it takes seconds
        when there are a hundred thousand of them, and all the pages would wait."""
        table = self.dbtable
        asked, rows = rows, table._append_rows(rows)
        with rows_lock:
            if not rows:
                if asked:           # a statement of another thread may have committed a part of them: it is there
                    table.read_again()
                return rows, dict(type="action", update="updates", index=-1, data=None, length=len(self))
            table.length += len(rows)
            table._bump_version()
            self.past()
            ids = [row[-1] for row in rows]
            index = table.index_of_id(min(ids))
            if index + len(rows) != len(self):
                self.between(ids)
            start, data = self.get_delta_chunk(index)
            return rows, self.tell("updates", start, data=list(data), length=len(self), added=len(rows))

    # ------------------------------------------------------------------ #
    #  List-compatible helpers                                             #
    # ------------------------------------------------------------------ #

    def insert(self, index, value):
        """
        Relational/graph DBs have no positional insert semantics; we append.
        *index* is accepted for API compatibility but ignored.
        """
        self.append(value)

    @locked
    def remove(self, value):
        """
        Remove the first row with the DB ID of *value*.

        Fix vs. original: the original did ``del self[value[-1]]`` which
        treated the DB ID as a list offset, silently deleting the wrong row
        when IDs had gaps.
        """
        target_id = self.id_of(value)
        index = self.place(target_id)
        if index is None:
            raise ValueError(f"Row with ID {target_id} not found in Dblist")
        del self[index]

    @locked
    def pop(self, index=-1):
        value = list(self[index])
        del self[index]
        return value

    @locked
    def clear(self, detach=False):
        """Delete the rows: of a selection (the found ones, the linked ones) those that are in it, and not the others of the table."""
        table = self.dbtable
        if not (table._clear() if self.cache is None else table.delete_rows([self.id_of(row) for row in self.cache])):
            raise ValueError("The database has not deleted the rows: those of another table may refer to them")
        if self.cache is None:
            self._synced_version += 1
            self.delta_list = {0: []}
        else:
            self.cache.clear()
        self.move()
        self.tell("updates", 0, data=[], length=0)
