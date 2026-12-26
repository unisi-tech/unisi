# Copyright © 2024 UNISI Tech. All rights reserved.
"""
Unit tests for unisi/dbunits.py -- the Dblist paginated proxy-list class,
plus the module-level at_iter() helper.

Organisation
────────────
  TestAtIter              - the at_iter() helper in isolation
  TestConstruction        - Dblist.__init__ contract
  TestBasicAccess         - __len__/__getitem__/slicing/__iter__/__str__
  TestSetItem             - __setitem__ and its guards
  TestRow                 - a cell assigned to a row of the list
  TestDelItem             - __delitem__, incl. the chunk-borrow-on-delete path
  TestFirstPortion        - __getstate__: the rows a table is sent with
  TestRemovePopInsert     - remove()/pop()/insert()
  TestSelection           - a list with a cache: found rows, rows near a point
  TestAppendExtend        - append()/extend(), incl. chunk-boundary regressions
  TestDirectDbtableBypass - self-healing when Dbtable is mutated directly
  TestUpdateCell          - update_cell() for node fields and relation fields
  TestChunkingStress      - randomised sequences of mutations vs. a plain
                             Python list reference model

Regression tests are marked "Regression:" in their docstring. Several of
these were found empirically (not from reading the code) by running
randomised operation sequences against a reference list and diffing --
TestChunkingStress is a permanent, deterministic version of that same
exercise.
"""
import copy
import pickle
import random

import pytest

from unisi.dbunits import Dblist, at_iter


class Viewer:
    """Who shows a list, as a table on a page does (page.Shown): what it is told, (update, index, key, cell)."""
    def __init__(self, rows):
        self.told, self.changes, self.lost = [], [], False
        rows.viewers.add(self)

    def tell(self, change, key, cell):
        self.told.append((change["update"], change["index"], key, cell))
        self.changes.append(change)


# ────────────────────────────────────────────────────────────────────────── #
#  at_iter                                                                    #
# ────────────────────────────────────────────────────────────────────────── #

class TestAtIter:
    def test_returns_element_at_position(self):
        assert at_iter(iter(["a", "b", "c"]), 1) == "b"

    def test_position_zero(self):
        assert at_iter(iter(["a", "b", "c"]), 0) == "a"

    def test_out_of_range_raises_index_error(self):
        with pytest.raises(IndexError):
            at_iter(iter(["a", "b"]), 5)

    def test_negative_times_always_raises(self):
        """enumerate() never produces a negative index, so a negative
        `times` can never match -- documents the existing contract rather
        than asserting it's the ideal API."""
        with pytest.raises(IndexError):
            at_iter(iter(["a", "b", "c"]), -1)

    def test_works_with_dict_key_iteration(self):
        """index2node_relation() relies on exactly this: iterating a
        dict's keys by position."""
        d = {"name": 1, "age": 2, "note": 3}
        assert at_iter(iter(d), 1) == "age"


# ────────────────────────────────────────────────────────────────────────── #
#  Construction                                                               #
# ────────────────────────────────────────────────────────────────────────── #

class TestConstruction:
    def test_live_mode_requires_init_list_or_cache(self, db):
        t = db.create_table("T", {"name": "TEXT"})
        with pytest.raises(AttributeError):
            Dblist(t)

    def test_live_mode_with_init_list(self, db):
        t = db.create_table("T", {"name": "TEXT"})
        lst = Dblist(t, init_list=[])
        assert len(lst) == 0  # driven by dbtable.length, not init_list's own size

    def test_cache_mode_truncates_to_limit(self, db):
        t = db.create_table("T", {"name": "TEXT"}, limit=2)
        lst = Dblist(t, cache=[["a"], ["b"], ["c"], ["d"]])
        assert len(lst) == 4  # __len__ uses len(cache) in cache-mode...
        assert lst.delta_list[0] == [["a"], ["b"]]  # ...but delta_list[0] is capped


# ────────────────────────────────────────────────────────────────────────── #
#  Basic access                                                               #
# ────────────────────────────────────────────────────────────────────────── #

class TestBasicAccess:
    def test_len_live_mode_tracks_dbtable_length(self, db, table):
        assert len(table.list) == 0
        table.list.append(["Alice", 30])
        assert len(table.list) == 1

    def test_len_cache_mode_tracks_cache(self, db, table):
        lst = Dblist(table, cache=[["a"], ["b"]])
        assert len(lst) == 2

    def test_getitem_positive_and_negative_index(self, db, table):
        table.list.append(["Alice", 30])
        table.list.append(["Bob", 25])
        assert table.list[0][0] == "Alice"
        assert table.list[-1][0] == "Bob"
        assert table.list[-2][0] == "Alice"

    def test_getitem_out_of_range_raises_index_error(self, db, table):
        table.list.append(["Alice", 30])
        with pytest.raises(IndexError):
            table.list[5]
        with pytest.raises(IndexError):
            table.list[-5]

    def test_get_delta_chunk_rejects_non_int_index(self, db, table):
        """A `get` value that isn't a real int (None over the wire, a bool,
        a str, ...) must resolve to the same "nothing here" sentinel the
        function already uses for a genuinely out-of-range index, not
        raise. Before this guard, `None < 0` inside get_delta_chunk raised
        TypeError, and since tables.get_chunk() is the WebSocket handler
        for the `get` event, that crash propagated out of the whole
        request and closed the client's connection with no response."""
        table.list.append(["Alice", 30])
        for bad in (None, "0", 1.5, [0], object()):
            assert table.list.get_delta_chunk(bad) == (-1, None)

    def test_getitem_slice_positive(self, db, table):
        for i in range(5):
            table.list.append([f"n{i}", i])
        assert [r[0] for r in table.list[1:3]] == ["n1", "n2"]

    def test_getitem_slice_negative_and_step(self, db, table):
        for i in range(5):
            table.list.append([f"n{i}", i])
        assert [r[0] for r in table.list[-3:]] == ["n2", "n3", "n4"]
        assert [r[0] for r in table.list[::2]] == ["n0", "n2", "n4"]

    def test_cache_mode_getitem(self, db, table):
        lst = Dblist(table, cache=[["a"], ["b"], ["c"]])
        assert lst[1] == ["b"]
        assert lst[-1] == ["c"]

    def test_iter_produces_independent_generators(self, db, table):
        """Nested `for i in lst: for j in lst: ...` must not interfere --
        each __iter__() call is documented to return a fresh generator."""
        for i in range(3):
            table.list.append([f"n{i}", i])

        outer_seen = []
        for i, row_i in enumerate(table.list):
            inner_seen = [row_j[0] for row_j in table.list]
            outer_seen.append((row_i[0], inner_seen))

        assert outer_seen == [
            ("n0", ["n0", "n1", "n2"]),
            ("n1", ["n0", "n1", "n2"]),
            ("n2", ["n0", "n1", "n2"]),
        ]

    def test_str_and_getstate(self, db, table):
        table.list.append(["Alice", 30])
        state = table.list.__getstate__()
        assert state["length"] == 1
        assert state["limit"] == table.limit
        assert state["data"] == [["Alice", 30, 1]]
        assert str(table.list) == str(state)


# ────────────────────────────────────────────────────────────────────────── #
#  __setitem__                                                                #
# ────────────────────────────────────────────────────────────────────────── #

class TestSetItem:
    def test_updates_cell_and_persists_to_db(self, db, table):
        row = table.list.append(["Alice", 30])
        table.list[0] = ["Alicia", 31, row[-1]]
        assert table.list[0] == ["Alicia", 31, row[-1]]
        assert table.read_rows()[0] == ["Alicia", 31, row[-1]]  # persisted, not just cached

    def test_negative_index(self, db, table):
        table.list.append(["Alice", 30])
        row2 = table.list.append(["Bob", 25])
        table.list[-1] = ["Bobby", 26, row2[-1]]
        assert table.list[1] == ["Bobby", 26, row2[-1]]

    def test_rejects_slice(self, db, table):
        table.list.append(["Alice", 30])
        with pytest.raises(NotImplementedError):
            table.list[0:1] = [["X", 1, 1]]

    def test_rejects_id_change(self, db, table):
        row = table.list.append(["Alice", 30])
        with pytest.raises(ValueError):
            table.list[0] = ["Alicia", 31, row[-1] + 999]

    def test_cache_mode_is_read_only(self, db, table):
        lst = Dblist(table, cache=[["a"], ["b"]])
        with pytest.raises(TypeError):
            lst[0] = ["z"]

    def test_out_of_range_raises_index_error(self, db, table):
        with pytest.raises(IndexError):
            table.list[0] = ["x", 1, 1]


# ────────────────────────────────────────────────────────────────────────── #
#  A cell of a row                                                            #
# ────────────────────────────────────────────────────────────────────────── #

class TestRow:
    """`rows[0][1] = 'x'` of docs/persistent_tables.md, 3.4"""

    @pytest.fixture
    def rows(self, table):
        table.list.extend([["Ann", 30], ["Bob", 25], ["Cid", 41]])
        return table.list

    def test_regression_a_cell_goes_to_the_db(self, rows, table):
        """It changed the copy of the row in the memory only, and the next change of the table took it away."""
        rows[1][0] = "Bobby"
        for row in rows:
            row[1] += 1
        assert table.read_rows() == list(rows) == [["Ann", 31, 1], ["Bobby", 26, 2], ["Cid", 42, 3]]

    def test_the_row_has_what_is_stored(self, rows):
        row = rows[0]
        row[1] = "007"
        assert row == ["Ann", 7, 1]

    def test_several_cells(self, rows, table):
        rows[-1][:2] = ["Cidney", 42]
        rows[0][-2] = 31
        assert table.read_rows() == [["Ann", 31, 1], ["Bob", 25, 2], ["Cidney", 42, 3]]

    def test_the_row_is_found_by_its_id(self, rows, table):
        cid = rows[2]
        del rows[0]
        cid[1] = 42
        assert table.read_rows() == [["Bob", 25, 2], ["Cid", 42, 3]]
        del rows[1]
        with pytest.raises(ValueError):
            cid[1] = 43

    def test_the_id_does_not_change(self, rows, table):
        with pytest.raises(IndexError):
            rows[0][2] = 5
        with pytest.raises(ValueError):
            rows[0][1:] = [30, 5]
        with pytest.raises(IndexError):
            rows[0][3] = 5
        assert table.read_rows()[0] == ["Ann", 30, 1]

    def test_of_found_rows(self, rows, table):
        found = table.search_rows("b")
        found[0][0] = "Robert"
        assert found[0] == rows[1] == table.read_row(2) == ["Robert", 25, 2]

    def test_of_two_found_rows_with_the_same_last_cell(self, rows, table):
        """Two at the same distance: the second is the second after the first has gone, too."""
        near = Dblist(table, cache=[row + [1.5] for row in table.read_rows()])
        bob, cid = near[1], near[2]
        del near[0]
        bob[0], cid[0] = "Robert", "Cidney"
        assert [row[:2] for row in near] == [["Robert", 25], ["Cidney", 41]]
        assert table.read_rows() == [["Robert", 25, 2], ["Cidney", 41, 3]]

    def test_a_copy_is_a_list_as_any_other(self, rows, table):
        row = rows[0]
        for other in row[:], list(row), copy.copy(row), copy.deepcopy(row), pickle.loads(pickle.dumps(row)), rows.pop(0):
            assert type(other) is list and other == ["Ann", 30, 1] and row.index(30) == 1
            other[0] = "nobody"
        assert table.read_rows() == [["Bob", 25, 2], ["Cid", 41, 3]]


# ────────────────────────────────────────────────────────────────────────── #
#  __delitem__                                                                #
# ────────────────────────────────────────────────────────────────────────── #

class TestDelItem:
    def test_deletes_by_position_and_persists(self, db, table):
        table.list.append(["Alice", 30])
        table.list.append(["Bob", 25])
        del table.list[0]
        assert [r[0] for r in table.list] == ["Bob"]
        assert table.read_rows() == [["Bob", 25, 2]]  # gone from the DB too

    def test_deletes_the_correct_row_when_ids_have_gaps(self, db, table):
        """The critical invariant this class documents: the DB receives
        the row's actual ID, never the list offset, so a deletion earlier
        in the list can't cause a *later* delete-by-offset to hit the
        wrong row."""
        table.list.append(["Alice", 30])   # ID 1
        table.list.append(["Bob", 25])     # ID 2
        table.list.append(["Carol", 40])   # ID 3
        del table.list[0]                  # removes Alice (ID 1); Bob shifts to offset 0
        del table.list[0]                  # must remove Bob (ID 2), NOT re-hit ID 1
        assert [r[0] for r in table.list] == ["Carol"]
        assert table.read_rows() == [["Carol", 40, 3]]

    def test_negative_index(self, db, table):
        table.list.append(["Alice", 30])
        table.list.append(["Bob", 25])
        del table.list[-1]
        assert [r[0] for r in table.list] == ["Alice"]

    def test_slice_deletion(self, db, table):
        for i in range(5):
            table.list.append([f"n{i}", i])
        del table.list[1:3]
        assert [r[0] for r in table.list] == ["n0", "n3", "n4"]

    def test_out_of_range_raises_index_error(self, db, table):
        with pytest.raises(IndexError):
            del table.list[0]

    def test_regression_several_rows_by_their_numbers(self, db, table):
        """`del rows[[0, 2, 5]]` of docs/persistent_tables.md, 3.5: it was a TypeError"""
        table.list.extend([[f"n{i}", i] for i in range(8)])
        del table.list[[2, 0, 5, 2, -1]]
        assert [r[0] for r in table.list] == ["n1", "n3", "n4", "n6"]
        with pytest.raises(IndexError):
            del table.list[[0, 4]]
        assert len(table.list) == 4                     # none of them
        found = table.search_rows("n")
        del found[(0, 1)]
        assert [r[0] for r in found] == [r[0] for r in table.read_rows()] == ["n4", "n6"]

    def test_borrows_from_next_chunk_when_a_full_chunk_shrinks(self, db):
        """
        When a chunk that was exactly at `limit` loses one row, __delitem__
        borrows the first row of the next cached chunk to keep offsets
        aligned, then evicts that next chunk (its own offsets are now
        stale by one). This test pins that exact mechanism down at a small
        limit where it's easy to see chunk boundaries move.
        """
        t = db.create_table("T", {"name": "TEXT"}, limit=3)
        for i in range(6):
            t.list.append([f"n{i}"])
        # append() only patches a chunk it already knows the full contents
        # of (see its docstring); the second chunk was never read yet, so
        # it isn't cached until something actually reads from it -- do
        # that explicitly so both chunks are warm before exercising the
        # borrow-on-delete path below.
        list(t.list)
        assert list(t.list.delta_list.keys()) == [0, 3]

        del t.list[1]  # remove n1 from the first (full) chunk

        # Chunk 3 was evicted immediately (borrowed-from, so its own
        # offsets are now stale by one) -- check this *before* any further
        # read, since a subsequent read would transparently (and
        # correctly) re-fetch and re-populate it again.
        assert list(t.list.delta_list.keys()) == [0]
        assert t.list.delta_list[0] == [["n0", 1], ["n2", 3], ["n3", 4]]

        assert [r[0] for r in t.list] == ["n0", "n2", "n3", "n4", "n5"]


# ────────────────────────────────────────────────────────────────────────── #
#  The first portion: the rows a table goes to a page with                    #
# ────────────────────────────────────────────────────────────────────────── #

class TestFirstPortion:
    @pytest.fixture
    def names(self, db):
        """names() -> the names in the first portion of a table of 7 rows, 3 to a portion"""
        self.table = db.create_table("T", {"name": "TEXT"}, limit=3)
        self.table.list.extend([[f"n{i}"] for i in range(7)])
        return lambda: [row[0] for row in self.table.list.__getstate__()["data"]]

    def test_regression_a_cell_edited_beyond_it_does_not_take_it_away(self, names):
        """The edit drops the portions that were read, the first one was then taken without reading it again: KeyError: 0,
        and no page with the table opened any more."""
        self.table.list.update_cell(5, 0, "edited")
        assert names() == ["n0", "n1", "n2"]

    def test_regression_it_has_what_was_changed_past_the_list(self, names):
        self.table.append_row(["n7"])
        self.table.delete_row(1)
        assert names() == ["n1", "n2", "n3"]

    def test_regression_it_stays_full_when_the_next_one_was_not_read(self, names):
        self.table.init_list()          # nothing is read but the first portion, as after a start
        del self.table.list[1]
        assert names() == ["n0", "n2", "n3"]
        del self.table.list[0:3]
        assert names() == ["n4", "n5", "n6"]
        del self.table.list[0]
        assert names() == ["n5", "n6"]

    def test_of_an_empty_table(self, names):
        self.table.list.clear()
        assert names() == []
        self.table.append_row(["again"])
        assert names() == ["again"]


# ────────────────────────────────────────────────────────────────────────── #
#  remove / pop / insert                                                      #
# ────────────────────────────────────────────────────────────────────────── #

class TestRemovePopInsert:
    def test_remove_finds_row_by_id_even_with_gaps(self, db, table):
        table.list.append(["Alice", 30])
        bob = table.list.append(["Bob", 25])
        table.list.append(["Carol", 40])
        del table.list[0]  # Alice gone; offsets shift, Bob now at position 0

        table.list.remove(bob)  # must still find Bob by ID, not stale offset

        assert [r[0] for r in table.list] == ["Carol"]

    def test_remove_raises_value_error_when_not_found(self, db, table):
        table.list.append(["Alice", 30])
        with pytest.raises(ValueError):
            table.list.remove(["Ghost", 0, 999_999])

    def test_pop_default_removes_last(self, db, table):
        table.list.append(["Alice", 30])
        last = table.list.append(["Bob", 25])
        popped = table.list.pop()
        assert popped == last
        assert [r[0] for r in table.list] == ["Alice"]

    def test_pop_explicit_index(self, db, table):
        first = table.list.append(["Alice", 30])
        table.list.append(["Bob", 25])
        popped = table.list.pop(0)
        assert popped == first
        assert [r[0] for r in table.list] == ["Bob"]

    def test_insert_ignores_index_and_appends(self, db, table):
        table.list.append(["Alice", 30])
        table.list.insert(0, ["Bob", 25])  # index 0 requested...
        assert [r[0] for r in table.list] == ["Alice", "Bob"]  # ...but appended


# ────────────────────────────────────────────────────────────────────────── #
#  A selection of the rows                                                    #
# ────────────────────────────────────────────────────────────────────────── #

class TestSelection:
    """Its numbers are its own, the rows are those of the table."""

    @pytest.fixture
    def names(self, db):
        """names(rows) -> the first cells; the table has 25 rows, 10 to a portion"""
        self.table = db.create_table("T", {"name": "TEXT"}, limit=10)
        self.table.list.extend([[f"n{i}"] for i in range(25)])
        return lambda rows: [row[0] for row in rows]

    def test_regression_deletes_go_to_the_rows_that_are_shown(self, names):
        """The row was taken out of a copy, not of the selection: the second delete came to the row deleted already."""
        found = self.table.search_rows("n1")            # n1, n10 ... n19 -- the first ten of them
        del found[0]
        del found[0]
        assert names(found) == [f"n{i}" for i in range(11, 19)]
        left = [f"n{i}" for i in range(25) if i not in (1, 10)]
        assert names(self.table.read_rows(limit=25)) == names(self.table.list) == left

    def test_regression_the_others_get_the_place_in_the_whole_table(self, names):
        found = self.table.search_rows("n2")            # n2, n20 ... n24
        whole, here = Viewer(self.table.list), Viewer(found)
        del found[1]
        assert whole.told == [("delete", 20, 21, None)] and here.told == [("delete", 1, 21, None)]

    def test_regression_the_others_are_told_of_a_cell_and_of_a_new_row(self, names):
        """Nobody was."""
        found = self.table.search_rows("n2")
        whole, here = Viewer(self.table.list), Viewer(found)
        found.update_cell(-1, 0, "edited")
        row = found.append(["new"])
        found.extend([["n26"], ["n27"]])
        assert whole.told == [("update", 24, 25, 0), ("add", 25, 26, None), ("updates", 20, None, None)]
        assert here.told == [("update", 5, 25, 0), ("add", 6, 26, None), ("updates", 0, None, None)]
        assert row == ["new", 26] and names(found) == ["n2", "n20", "n21", "n22", "n23", "edited", "new", "n26", "n27"]
        assert names(self.table.list)[-4:] == names(self.table.read_rows(after=24)) == ["edited", "new", "n26", "n27"]

    def test_clear(self, names):
        found = self.table.search_rows("n2")
        whole = Viewer(self.table.list)
        found.clear()
        assert len(found) == len(self.table.list) == 0 and whole.told == [("updates", 0, None, None)]

    def test_remove_and_pop(self, names):
        found = self.table.search_rows("n2")
        found.remove(self.table.list[20])               # n20, by the row of the whole list
        assert found.pop()[0] == "n24" and found.pop(0)[0] == "n2"
        assert names(found) == ["n21", "n22", "n23"]
        assert names(self.table.list) == [f"n{i}" for i in range(25) if i not in (2, 20, 24)]
        with pytest.raises(ValueError):
            found.remove(self.table.list[0])            # it is in the table, not in the selection

    def test_a_row_another_user_has_deleted_only_leaves_the_selection(self, names):
        found = self.table.search_rows("n2")
        del self.table.list[20]
        del found[1]
        assert names(found) == ["n2", "n21", "n22", "n23", "n24"] and len(self.table.list) == 24

    def test_regression_the_id_is_not_always_the_last_cell(self, db):
        """A row found near a point ends with the distance: it was taken for the ID, and another row was deleted or none."""
        places = db.create_table("P", {"name": str, "position": (float, float)})
        places.list.extend([[f"p{i}", [100 + i / 100, 13.0]] for i in range(6)])
        near = places.search_within_radius("position", 13.0, 100.032, 1.5)
        assert [row[0] for row in near] == ["p3", "p4", "p2"]
        del near[0]
        near.remove(near[0])
        assert [row[0] for row in near] == ["p2"]
        assert [row[0] for row in places.list] == ["p0", "p1", "p2", "p5"]


# ────────────────────────────────────────────────────────────────────────── #
#  append() / extend() -- including chunk-boundary regressions               #
# ────────────────────────────────────────────────────────────────────────── #

class TestAppendExtend:
    def test_append_returns_stored_row_with_id(self, db, table):
        row = table.list.append(["Alice", 30])
        assert row == ["Alice", 30, 1]

    def test_append_updates_length_and_content(self, db, table):
        table.list.append(["Alice", 30])
        table.list.append(["Bob", 25])
        assert len(table.list) == 2
        assert [r[0] for r in table.list] == ["Alice", "Bob"]

    def test_the_row_that_is_given_is_a_copy(self, db, table):
        """What was put in it was shown as if it were in the DB."""
        row = table.list.append(["Alice", 30])
        row[0] = "Bob"
        assert table.list[0][0] == "Alice"

    def test_append_failure_returns_none_and_does_not_grow_list(self, db, table):
        result = table.list.append({"no_such_column": "x"})
        assert result is None
        assert len(table.list) == 0

    def test_extend_returns_update_dict_and_grows_list(self, db, table):
        update = table.list.extend([["Alice", 30], ["Bob", 25]])
        assert update["length"] == 2
        assert [r[0] for r in table.list] == ["Alice", "Bob"]

    def test_extend_empty_list(self, db, table):
        update = table.list.extend([])
        assert update["length"] == 0
        assert len(table.list) == 0

    def test_regression_repeated_append_across_chunk_boundary(self, db):
        """
        Regression (severe): append() used to fetch get_delta_chunk(index)
        *after* inserting and unconditionally append the new row to
        whatever it got back. The first time a chunk boundary was crossed
        (e.g. the 4th row at limit=3), that chunk wasn't cached yet, so
        get_delta_chunk did a fresh DB read -- which *already* included
        the row just inserted (the insert commits immediately) -- and then
        the row was appended to it a second time. The result: the new row
        was duplicated in the cache and the true next row silently
        vanished from view, corrupting any table that grew past `limit`
        rows through ordinary table.rows.append() calls (the standard "add
        a row" UI flow).
        """
        t = db.create_table("T", {"name": "TEXT"}, limit=3)
        for i in range(7):
            t.list.append([f"n{i}"])

        names = [r[0] for r in t.list]
        assert names == [f"n{i}" for i in range(7)]  # no duplicates, nothing missing
        assert len(t.list) == 7

    def test_regression_extend_across_a_chunk_boundary_left_by_append(self, db):
        """
        Regression: after the append() fix above, a chunk a plain
        append() loop crosses is deliberately left *uncached* (rather than
        risk fabricating wrong content). extend() then has to cope with
        starting mid-way through such an uncached chunk without assuming
        it's empty -- the original bulk-fill logic did assume that,
        writing the new rows at local offset 0 of that chunk regardless of
        how many pre-existing (uncached) rows were already there,
        misaligning every chunk from that point on.
        """
        t = db.create_table("T", {"name": "TEXT"}, limit=3)
        for i in range(5):  # chunk 0 full [n0,n1,n2]; chunk 3 has n3,n4 but is uncached
            t.list.append([f"n{i}"])

        t.list.extend([["nE"], ["nF"]])

        assert [r[0] for r in t.list] == ["n0", "n1", "n2", "n3", "n4", "nE", "nF"]

    def test_regression_extend_then_extend_again_stays_aligned(self, db):
        t = db.create_table("T", {"name": "TEXT"}, limit=3)
        t.list.extend([["n0"], ["n1"], ["n2"], ["n3"]])  # crosses one boundary already
        t.list.extend([["n4"], ["n5"], ["n6"], ["n7"], ["n8"]])

        assert [r[0] for r in t.list] == [f"n{i}" for i in range(9)]

    @pytest.mark.parametrize("limit", [1, 2, 3, 4])
    def test_regression_append_across_boundary_at_various_limits(self, db, limit):
        t = db.create_table("T", {"name": "TEXT"}, limit=limit)
        for i in range(10):
            t.list.append([f"n{i}"])
        assert [r[0] for r in t.list] == [f"n{i}" for i in range(10)]


# ────────────────────────────────────────────────────────────────────────── #
#  Bypassing Dblist via direct Dbtable calls (self-healing cache)             #
# ────────────────────────────────────────────────────────────────────────── #

class TestDirectDbtableBypass:
    """
    Dbtable.append_row/append_rows/delete_row/delete_rows/clear are public
    methods that a bulk-loading script might call directly instead of going
    through table.list. Dblist detects this via Dbtable._version (bumped by
    each of those methods, AND -- since the regression tests below -- by
    Database.update_row() too, whether called directly or via Dbtable.
    assign_row()/Dblist.update_cell(), both of which route through it) and
    drops its stale chunk cache the next time it needs to decide whether
    that cache can be trusted -- see Dblist._sync_cache()'s docstring.
    """

    def test_regression_direct_append_row_does_not_crash_dblist(self, db):
        """
        Regression: calling dbtable.append_row() directly left
        dbtable.list.delta_list holding the pre-insert (too-short, e.g.
        still `{0: []}` for a freshly-created table) cache while
        dbtable.length correctly advanced. The next read through
        dbtable.list computed valid-looking bounds from the *correct*
        length but then indexed into the *stale* chunk, raising
        IndexError instead of transparently reading fresh data.
        """
        t = db.create_table("T", {"name": "TEXT"})
        for i in range(5):
            t.append_row([f"n{i}"])  # bypasses t.list entirely

        assert len(t.list) == 5
        assert [r[0] for r in t.list] == [f"n{i}" for i in range(5)]

    def test_regression_direct_delete_row_is_not_served_stale_afterwards(self, db):
        """Regression: a direct delete_row() call correctly updated
        dbtable.length but never touched dbtable.list's cache, so reads
        through dbtable.list kept returning the deleted row (and omitted
        the real last row) instead of the true, post-delete contents."""
        t = db.create_table("T", {"name": "TEXT"})
        for i in range(5):
            t.list.append([f"n{i}"])

        row_id = t.list[1][-1]  # n1's real DB id
        t.delete_row(row_id)  # bypasses t.list entirely

        assert [r[0] for r in t.list] == ["n0", "n2", "n3", "n4"]

    def test_regression_direct_update_row_is_not_served_stale(self, db):
        """
        Regression: Dbtable._version was previously bumped ONLY by
        append_row/append_rows/delete_row/delete_rows/clear -- every
        method that changes row *count* -- never by a plain value UPDATE
        (Database.update_row(), called directly or via Dbtable.
        assign_row()/Dblist.update_cell()). A Dblist that had already
        cached the affected row's chunk kept serving the pre-update value
        forever, since nothing about a value-only change ever invalidated
        it. Caught live, not just here: in an application built on this
        table, a webhook handler's second call re-checking a status flag
        it had itself just set to 'accepted' a moment earlier (via a
        direct db.update_row(), same as here) still saw 'pending', and
        went on to accept the same request twice.
        """
        t = db.create_table("T", {"name": "TEXT", "status": "TEXT"})
        t.list.append(["Alice", "pending"])
        row_id = t.list[0][-1]
        list(t.list)  # ensure the chunk is actually cached, not just appended

        db.update_row("T", row_id, {"status": "accepted"})  # bypasses t.list entirely

        assert t.list[0][1] == "accepted"

    def test_regression_assign_row_update_is_not_served_stale(self, db):
        """Same regression as above, via assign_row() -- which itself
        calls Database.update_row() (see db.py) and so is fixed by the
        same one-line change, not by anything specific to assign_row()."""
        t = db.create_table("T", {"name": "TEXT", "age": "INTEGER"})
        row = t.append_row(["Alice", 30])
        list(t.list)

        t.assign_row(["Alice", 31, row[-1]])

        assert t.list[0][1] == 31

    def test_regression_self_heals_even_when_only_len_was_checked_in_between(self, db):
        """
        Regression: the cache-staleness check originally lived only inside
        get_delta_chunk(), which len() never calls. A direct bypass
        mutation followed by nothing but a len() check (a very natural
        thing to do -- e.g. logging progress) left append()'s "is this
        chunk already cached?" probe looking at a dict key that was
        stale-but-still-present, so it wrongly treated the chunk as known-
        good and hand-appended onto genuinely stale data.
        """
        t = db.create_table("T", {"name": "TEXT"}, limit=1)
        t.list.append(["n0"])
        row_id = t.list[0][-1]

        t.delete_row(row_id)  # direct bypass
        _ = len(t.list)  # only a length check in between -- no indexing at all

        t.list.append(["n1"])  # must not silently merge into the stale chunk 0

        assert [r[0] for r in t.list] == ["n1"]

    def test_direct_append_rows_bulk_bypass(self, db):
        t = db.create_table("T", {"name": "TEXT"}, limit=2)
        t.list.append(["n0"])
        t.append_rows([["n1"], ["n2"], ["n3"]])  # bypasses t.list
        assert [r[0] for r in t.list] == ["n0", "n1", "n2", "n3"]

    def test_init_list_reads_the_same_list_again(self, db):
        """It is the rows of the tables of all the sessions: with a second list some of them kept the old one."""
        t = db.create_table("T", {"name": "TEXT"}, limit=2)
        t.list.extend([["n0"], ["n1"], ["n2"]])
        t.list.link = link = (None, [], None)
        shown = t.list
        db.execute("UPDATE T SET name = 'by another process' WHERE ID = 1")
        db.execute("DELETE FROM T WHERE ID = 3")
        t.init_list()
        assert t.list is shown and shown.link is link
        assert [r[0] for r in shown] == ["by another process", "n1"]

    def test_direct_clear_bypass(self, db):
        t = db.create_table("T", {"name": "TEXT"})
        t.list.append(["n0"])
        t.list.append(["n1"])
        t.clear()  # bypasses t.list
        assert len(t.list) == 0
        assert list(t.list) == []

    def test_mixed_direct_and_list_mutations_stay_consistent(self, db):
        """A broader smoke test mixing both APIs repeatedly."""
        t = db.create_table("T", {"name": "TEXT"}, limit=2)
        t.list.append(["a"])
        t.append_row(["b"])
        t.list.append(["c"])
        row_id = t.list[0][-1]
        t.delete_row(row_id)
        t.list.append(["d"])
        t.append_rows([["e"], ["f"]])

        assert [r[0] for r in t.list] == ["b", "c", "d", "e", "f"]


# ────────────────────────────────────────────────────────────────────────── #
#  update_cell (graph / relation cell editing)                                #
# ────────────────────────────────────────────────────────────────────────── #

class TestUpdateCell:
    def test_updates_a_node_field_and_persists(self, db, table):
        row = table.list.append(["Alice", 30])
        update = table.list.update_cell(0, 1, 31)  # cell 1 == 'age'
        assert update["data"] == ["Alice", 31, row[-1]]
        assert table.read_rows()[0] == ["Alice", 31, row[-1]]

    def test_updates_the_first_field(self, db, table):
        table.list.append(["Alice", 30])
        table.list.update_cell(0, 0, "Alicia")  # cell 0 == 'name'
        assert table.read_rows()[0][0] == "Alicia"

    def test_cache_mode_updates_db_and_memory_but_returns_none(self, db, table):
        row = table.list.append(["Alice", 30])
        lst = Dblist(table, cache=[["Alice", 30, row[-1]]])

        result = lst.update_cell(0, 1, 99)

        assert result is None  # "no streaming update in cache-mode"
        assert lst[0][1] == 99  # in-memory cache patched
        assert table.read_rows()[0][1] == 99  # and the DB write still happened

    def test_updates_a_relation_field_via_link(self, db):
        """
        update_cell's relation-field branch reads
        self.dbtable.list.link == (link_table, [payload_field_names],
        junction_table_id), which tables.py sets dynamically for
        many-to-many relations (see tables.py's
        `self.rows.link = self.rows.dbtable.link_info`). link[0] (the
        link_table object) is never read by update_cell itself, so a
        placeholder stands in for it here.

        Cells beyond the node columns only exist on rows shaped by
        calc_linked_rows(..., include_rels=True) (node fields + node ID +
        relation payload + relation ID) -- a plain dbtable.list row has no
        such slots, so this uses that shape, matching how tables.py
        actually reassigns self.rows to a linked-rows Dblist for a
        many-to-many filtered Table view.
        """
        orders = db.create_table("Orders", {"item": "TEXT"})
        users = db.create_table("Users", {"name": "TEXT"})
        relname, _ = orders.setup_junction("Users", {"qty": "INTEGER"})
        u = users.append_row(["Alice"])
        o = orders.append_row(["Widget"])
        link = orders.add_link(o[-1], "Users", u[-1], {"qty": 3}, link_index_name=relname)
        link_id = link[-1]

        linked = orders.calc_linked_rows(relname, [u[-1]], "Users", include_rels=True)
        # index2node_relation() always reads self.dbtable.list.link (the
        # canonical live Dblist), regardless of which Dblist update_cell()
        # is actually called on -- tables.py sets it there once at Table
        # construction time and every calc_linked_rows() result shares the
        # same underlying dbtable, so this is where it belongs, not on
        # `linked` itself.
        orders.list.link = (None, ["qty"], relname)
        assert linked[0] == ["Widget", o[-1], 3, link_id]

        # len(table_fields) == 1 ('item') is the implicit node-ID cell;
        # the first relation field ('qty') is the next one after that.
        result = linked.update_cell(0, 2, 9, id=link_id)

        assert result is None  # cache-mode: no streaming update
        assert linked[0] == ["Widget", o[-1], 9, link_id]  # patched in memory
        assert db.qlist(f"SELECT qty FROM [{relname}] WHERE ID = ?", (link_id,)) == [[9]]

    def test_regression_a_relation_field_goes_to_the_link_of_its_row(self, db):
        """The `id` of a message is the number of the row on the page; it was taken for the ID of the link."""
        orders = db.create_table("Orders", {"item": "TEXT"})
        users = db.create_table("Users", {"name": "TEXT"})
        relname, _ = orders.setup_junction("Users", {"qty": "INTEGER"})
        orders.list.link = (None, ["qty"], relname)
        ann, bob = (users.append_row([name])[-1] for name in ("Ann", "Bob"))
        for item, who in ("apple", bob), ("pear", ann), ("plum", ann):
            orders.add_link(orders.append_row([item])[-1], "Users", who, link_index_name=relname)

        of_ann = orders.calc_linked_rows(relname, [ann], "Users", include_rels=True)
        of_ann.update_cell(1, 2, 7, id=1)

        assert [(row[0], row[2]) for row in of_ann] == [("pear", None), ("plum", 7)]
        assert db.qlist(f"SELECT src_id, qty FROM [{relname}] ORDER BY ID") == [[1, None], [2, None], [3, 7]]
        with pytest.raises(IndexError):                 # a row of the whole list has no such cell
            orders.list.update_cell(0, 2, 7, id=1)

    def test_updating_the_implicit_id_cell_raises(self, db):
        """Documents existing behaviour rather than asserting it's ideal:
        the cell index that lands exactly on the row's own (non-editable)
        ID column falls through index2node_relation's relation branch with
        a negative offset, which at_iter always rejects."""
        orders = db.create_table("Orders", {"item": "TEXT"})
        orders.list.link = (None, [], "Orders2Whatever")
        orders.list.append(["Widget"])
        with pytest.raises(IndexError):
            orders.list.update_cell(0, 1, "x")  # cell 1 == len(table_fields) == the ID


# ────────────────────────────────────────────────────────────────────────── #
#  Those who show the rows are told of the changes                            #
# ────────────────────────────────────────────────────────────────────────── #

class TestTell:
    @pytest.fixture
    def rows(self, db):
        rows = db.create_table("T", {"name": "TEXT", "n": "INTEGER"}, limit=10).list
        rows.extend([[f"n{i}", i] for i in range(25)])
        return rows

    def test_each_change(self, rows):
        viewer = Viewer(rows)
        del rows[3]
        rows.update_cell(-1, 1, "7")
        rows[0] = ["zero", 0, 1]
        rows[1][0] = "one"
        rows.append(["new", 1])
        rows.extend([[f"more{i}", i] for i in range(12)])
        rows.clear()
        assert viewer.told == [("delete", 3, 4, None), ("update", 23, 25, 1), ("update", 0, 1, None), ("update", 1, 2, 0),
                               ("add", 24, 26, None), ("updates", 20, None, None), ("updates", 0, None, None)]
        assert viewer.changes[1] == {"type": "action", "update": "update", "index": 23, "data": ["n24", 7, 25]}
        assert viewer.changes[-2]["length"] == 37 and [row[0] for row in viewer.changes[-2]["data"]] == \
            ["n21", "n22", "n23", "n24", "new", "more0", "more1", "more2", "more3", "more4"]
        assert viewer.changes[-1] == {"type": "action", "update": "updates", "index": 0, "data": [], "length": 0}

    def test_what_is_told_does_not_change_after_that(self, rows):
        viewer = Viewer(rows)
        rows.append(["new", 1])
        rows.extend([["more", 1]])
        rows[25][0] = "changed"
        del rows[25]
        assert viewer.changes[0]["data"][0] == "new" and len(viewer.changes[1]["data"]) == 7

    def test_nothing_is_told_of_what_is_not_done(self, rows, db):
        viewer = Viewer(rows)
        rows.append({"no_such_column": 1})
        rows.extend([])
        rows.extend([{"no_such_column": 1}])
        for wrong in (lambda: rows.update_cell(99, 0, "x"), lambda: rows.__delitem__(99), lambda: rows.update_cell(0, 2, 99)):
            with pytest.raises(IndexError):
                wrong()
        assert viewer.told == [] and len(rows) == 25

    @pytest.mark.parametrize("change", [lambda rows: rows.__delitem__(1), lambda rows: rows.pop(1), lambda rows: rows.clear()])
    def test_regression_a_row_that_the_database_does_not_delete_stays(self, rows, db, change):
        """Rows of another table refer to it: it went from the list, and was there again after a restart."""
        goods = db.create_table("Goods", {"name": "TEXT"})
        goods.setup_fk("T")
        goods.list.append(["apple", 2])
        viewer = Viewer(rows)
        with pytest.raises(ValueError, match="has not deleted"):
            change(rows)
        assert [row[-1] for row in rows] == list(range(1, 26)) and viewer.told == []

    def test_regression_what_the_database_does_not_take_is_an_error(self, rows, db):
        db.execute("CREATE UNIQUE INDEX one ON T (name)")
        for write in (lambda: rows.update_cell(3, 0, "n5"), lambda: rows.__setitem__(3, ["n5", 3, 4])):
            with pytest.raises(ValueError, match="has not taken"):
                write()
        assert rows[3] == ["n3", 3, 4]

    def test_a_change_leaves_the_portions_that_have_been_read(self, rows, monkeypatch):
        """Each cell that was edited had all of them read again."""
        list(rows)
        reads = []
        monkeypatch.setattr(rows.dbtable, "read_rows", lambda *a, **k: reads.append(1) or [])
        rows.update_cell(12, 0, "x")
        rows[22][1] = 5
        rows[3] = ["y", 3, 4]
        assert (rows[12][0], rows[22][1], rows[3][0]) == ("x", 5, "y") and len(list(rows)) == 25 and reads == []

    def test_a_change_past_the_list_makes_the_numbers_of_others_worthless(self, rows):
        viewer = Viewer(rows)
        rows.dbtable.delete_row(2)
        assert rows[1][0] == "n2" and viewer.lost and viewer.told == []

    def test_reading_the_same_from_the_database_again_is_no_change(self, rows, db):
        viewer = Viewer(rows)
        rows.dbtable.init_list()
        assert not viewer.lost
        db.execute("DELETE FROM T WHERE ID = 20")
        rows.dbtable.init_list()
        assert viewer.lost and len(rows) == 24

    def test_regression_the_rows_read_before_a_link_have_its_cell(self, rows, db):
        """The ID stood in its place, in the first portion."""
        db.create_table("Masters", {"name": "TEXT"})
        rows.dbtable.setup_fk("Masters")
        assert rows[0] == ["n0", 0, None, 1] and rows[20] == ["n20", 20, None, 21]


# ────────────────────────────────────────────────────────────────────────── #
#  Randomised stress test                                                     #
# ────────────────────────────────────────────────────────────────────────── #

class TestChunkingStress:
    """
    A deterministic, seeded version of the exploratory script used to find
    the append()/extend() chunk-boundary bugs and the direct-Dbtable-bypass
    staleness bug above: run a random sequence of mutations through both
    Dblist's public API and Dbtable's raw API, and after every single step,
    assert the *entire* visible content matches a plain Python list used as
    the reference model. Any future regression in the chunk bookkeeping --
    even one no specific test above happens to cover -- has a good chance
    of showing up here.
    """

    OPS = ["append", "extend", "delete", "direct_append", "direct_extend", "direct_delete"]

    def _run(self, db, seed: int, limit: int, n_ops: int):
        rng = random.Random(seed)
        t = db.create_table("T", {"name": "TEXT"}, limit=limit)
        reference: list[str] = []
        next_id = [0]

        def make_names(k=1):
            names = [f"n{next_id[0] + i}" for i in range(k)]
            next_id[0] += k
            return names

        for op_index in range(n_ops):
            op = rng.choice(self.OPS)
            if op == "append":
                name = make_names()[0]
                t.list.append([name])
                reference.append(name)
            elif op == "extend":
                names = make_names(rng.randint(1, 4))
                t.list.extend([[n] for n in names])
                reference.extend(names)
            elif op == "delete" and reference:
                idx = rng.randrange(len(reference))
                del t.list[idx]
                del reference[idx]
            elif op == "direct_append":
                name = make_names()[0]
                t.append_row([name])
                reference.append(name)
            elif op == "direct_extend":
                names = make_names(rng.randint(1, 4))
                t.append_rows([[n] for n in names])
                reference.extend(names)
            elif op == "direct_delete" and reference:
                idx = rng.randrange(len(reference))
                row_id = t.list[idx][-1]
                t.delete_row(row_id)
                del reference[idx]
            else:
                continue

            first = [r[0] for r in t.list.__getstate__()["data"]]
            assert first == reference[:limit], f"seed={seed} limit={limit} op#{op_index}={op}: the first portion is {first}"
            actual = [r[0] for r in t.list] if rng.random() < .5 else reference     # the portions are not always read
            assert actual == reference, (
                f"seed={seed} limit={limit} op#{op_index}={op}: "
                f"expected {reference}, got {actual}"
            )
            assert len(t.list) == len(reference)

    @pytest.mark.parametrize("limit", [1, 2, 3, 5, 100])
    @pytest.mark.parametrize("seed", range(10))
    def test_random_mutation_sequence_matches_reference_list(self, db, seed, limit):
        self._run(db, seed=seed, limit=limit, n_ops=40)
