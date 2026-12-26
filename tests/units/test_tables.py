# Copyright © 2024 UNISI Tech. All rights reserved.
"""
Unit tests for unisi/tables.py: the module-level row handlers (get_chunk,
accept_cell_value, delete_table_row, append_table_row, delete_panda_row,
accept_panda_cell, append_panda_row) and the Table / PandaTable classes,
covering plain in-memory tables, pandas-backed tables, and persistent
(DB-backed) tables including linked (many-to-one and many-to-many) ones.

Persistent-table tests use the `memdb` fixture (see conftest.py): a fresh
in-memory Database wired in as Unishare.db, plus a FakeUser wired in as
User.last_user so Unishare.handle(...) (used for the unconditional `search`
handler, and for `changed`/`filter` on linked tables) has somewhere real to
register into.

A note on writing cell values in persistent-table tests: they go through
accept_cell_value → Dblist.update_cell(), which is what the framework's own
`modify` handler calls -- `table.modify(table, {...})`. `table.rows[i][j] =
value` comes to update_cell() too (tests/db_units/test_dbunits.py, TestRow).

Regression tests for the bugs fixed alongside this suite are labelled
`test_regression_*`:

  * delete_table_row's guard checked `table.selected_list` (the table's own
    .value) instead of the `value` argument it was actually asked to
    delete -- calling the handler with an explicit value while .value
    didn't happen to match (e.g. a per-row delete button with no separate
    selection step) silently deleted nothing.
  * delete_panda_row left `pt.reset_index(...)` commented out, so deleting
    a row desynced the DataFrame's labels from its positions; the next
    append_panda_row (`df.loc[len(df)] = new_row`) could then silently
    overwrite an existing row instead of adding a new one -- real data
    loss, not just a cosmetic glitch.
  * changed_selection_causes__changing_links' many-to-many branch passed
    raw row-selection *indices* to add_links/delete_links where the DB
    layer expects actual row ids (it builds SQL directly from them) --
    selecting a child row to link it to the current master crashed with a
    FOREIGN KEY constraint failure, and deselecting one silently deleted
    nothing.
  * Table.__init__ decided many_to_one as `not prop_types`, i.e. "is the
    payload dict empty". link=[users, {}] -- many-to-many with no extra
    junction columns, documented in docs/persistent_tables.md §5.3 -- also
    has an empty prop_types dict, so it silently took the many-to-one
    branch too: Orders got a link_id FK column instead of an
    orders2users junction table. Fixed by deciding many_to_one from the
    *shape* of self.link (was a list/tuple given at all?) instead.
"""
import json
from dataclasses import dataclass, FrozenInstanceError
from typing import ClassVar, Optional

import pandas as pd
import pytest

from unisi.common import Unishare, toJson
from unisi.units import Unit, ChangedProxy
from unisi.persist import _json_ready, _smart_apply_dict
from unisi.tables import (
    Table, PandaTable, get_chunk, accept_cell_value, delete_table_row,
    append_table_row, delete_panda_row, accept_panda_cell, append_panda_row,
    row_values, _dataclass_instance, _blank_dataclass_row, _blank_row_like,
    _infer_row_type, _dataclass_from_dict,
    set_cell as set_row_cell,  # tables.py's per-row cell setter -- aliased
    # because this file already has its own `set_cell(table, delta, cell,
    # value)` test helper (below, "Table -- persistent") for writing
    # through the real modify path; the two are unrelated.
)


def plain(rows):
    """Unwrap a (possibly ChangedProxy-wrapped) rows collection into plain
    nested lists, so tests can compare with == instead of caring whether
    reactivity is active."""
    return [[cell for cell in row] for row in rows]


# ──────────────────────────────────────────────────────────────────────── #
#  Table -- non-persistent (no id=...)                                     #
# ──────────────────────────────────────────────────────────────────────── #

class TestTableNonPersistentDefaults:
    def test_bare_defaults(self):
        t = Table('t')
        assert t.headers == []
        assert t.type == 'table'
        assert t.value is None
        assert t.rows == []
        assert t.editing is False
        assert t.dense is True
        assert t.max_column_length == 40

    def test_max_column_length_override_is_respected(self):
        """unisi-programming-spec.md §12: max_column_length is a plain
        kwarg like any other -- an explicit value wins over the default,
        exactly like set_defaults treats headers/dense/editing/etc."""
        t = Table('t', max_column_length=80)
        assert t.max_column_length == 80

    def test_max_column_length_is_sent_to_the_client(self):
        """The server does no truncation itself -- it just has to put the
        number on the wire like any other attribute (unisi/units.py,
        Unit.__getstate__) so a client (uniqua's utable.vue) can apply it."""
        t = Table('t', max_column_length=25)
        encoded = json.loads(toJson(t))
        assert encoded['max_column_length'] == 25

    def test_explicit_headers_and_rows_are_respected(self):
        t = Table('t', headers=['Name', 'Age'], rows=[['Alice', 30]])
        assert t.headers == ['Name', 'Age']
        assert plain(t.rows) == [['Alice', 30]]

    def test_edit_true_by_default_wires_row_handlers(self):
        t = Table('t')
        assert t.delete is delete_table_row
        assert t.append is append_table_row
        assert t.modify is accept_cell_value

    def test_edit_false_leaves_row_handlers_unset(self):
        t = Table('t', edit=False)
        assert not hasattr(t, 'delete')
        assert not hasattr(t, 'append')
        assert not hasattr(t, 'modify')

    def test_is_base_table_list_is_falsy_for_non_persistent_table(self):
        t = Table('t')
        assert not t.is_base_table_list

    def test_panda_property_is_none_for_plain_table(self):
        t = Table('t')
        assert t.panda is None


class TestTableSelectedListAndCleanSelection:
    @pytest.mark.parametrize('value,expected', [
        (None, []),
        (2, [2]),
        (0, [0]),
        ([1, 2], [1, 2]),
        ([], []),
    ])
    def test_selected_list_normalises_value(self, value, expected):
        t = Table('t', value=value)
        assert t.selected_list == expected

    def test_clean_selection_resets_list_value_to_empty_list(self):
        t = Table('t', value=[1, 2])
        t.clean_selection()
        assert t.value == []

    def test_clean_selection_resets_scalar_value_to_none(self):
        t = Table('t', value=5)
        t.clean_selection()
        assert t.value is None

    def test_clean_selection_returns_self(self):
        t = Table('t')
        assert t.clean_selection() is t


class TestTableCompactView:
    def test_uses_all_rows_when_nothing_selected_and_table_is_small(self):
        t = Table('t', headers=['Name', 'Age'], rows=[['Alice', 30], ['Bob', 40]])
        assert t.compact_view == 't : Name: Alice,Age: 30;Name: Bob,Age: 40'

    def test_uses_only_selected_rows_when_a_selection_exists(self):
        t = Table('t', headers=['Name', 'Age'], rows=[['Alice', 30], ['Bob', 40]], value=1)
        assert t.compact_view == 't : Name: Bob,Age: 40'

    def test_large_table_with_no_selection_yields_empty_rows_section(self):
        from unisi.tables import max_len_rows4llm
        rows = [[f'name{i}', i] for i in range(max_len_rows4llm)]
        t = Table('t', headers=['Name', 'Age'], rows=rows)
        assert t.compact_view == 't : '


# ──────────────────────────────────────────────────────────────────────── #
#  accept_cell_value (non-persistent path)                                 #
# ──────────────────────────────────────────────────────────────────────── #

class TestAcceptCellValueNonPersistent:
    def test_numeric_string_is_coerced_to_float(self):
        t = Table('t', headers=['N'], rows=[[0]])
        t.modify(t, {'delta': 0, 'cell': 0, 'value': '42'})
        assert plain(t.rows) == [[42.0]]

    def test_bool_value_is_not_coerced_to_float(self):
        t = Table('t', headers=['Flag'], rows=[[False]])
        t.modify(t, {'delta': 0, 'cell': 0, 'value': True})
        assert plain(t.rows) == [[True]]

    def test_non_numeric_string_is_kept_as_is(self):
        t = Table('t', headers=['Name'], rows=[['']])
        t.modify(t, {'delta': 0, 'cell': 0, 'value': 'hello'})
        assert plain(t.rows) == [['hello']]

    def typed(self, table, *keys, delta=0, cell=0):
        """The field is sent after each key: the user types on in it."""
        for value in keys:
            table.modify(table, {'delta': delta, 'cell': cell, 'value': value})
        value = row_values(plain(table.rows)[delta])[cell]
        return value, type(value)

    @pytest.mark.parametrize("text", ["007", "12", "+79161234567", "1e3", "nan", "1.10", "", " x "])
    def test_regression_a_column_of_texts_keeps_what_is_typed(self, text):
        t = Table('t', headers=['Code'], rows=[["A1"], [None], [""], ["003"]])
        assert self.typed(t, text) == (text, str)
        assert self.typed(t, text, delta=1) == (text, str)

    @pytest.mark.parametrize("rows, text, value", [
        ([[30], [40]], "42", 42), ([[30], [40]], "4.5", 4.5), ([[30], [40]], "007", 7), ([[30], [40]], " 7 ", 7), ([[30], [40]], "1e3", 1000.0),
        ([[30], [40]], "+5", 5), ([[30], [40]], ".5", .5), ([[1.5], [None]], "3", 3.0), ([[1.5], [2]], "3", 3), ([[30], [40]], "12345678901234567890", 12345678901234567890),
        ([[30], [40]], "abc", "abc"), ([[30], [40]], "nan", "nan"), ([[30], [40]], "inf", "inf"), ([[30], [40]], "1_000", "1_000"), ([[30], [40]], "", ""),
        ([[30], [40]], "9" * 5000, "9" * 5000), ([[True], [30]], "4", 4)])
    def test_a_column_of_numbers_takes_numbers(self, rows, text, value):
        assert self.typed(Table('t', headers=['N'], rows=rows), text) == (value, type(value))

    @pytest.mark.parametrize("text, value", [
        ("007", "007"), ("12", 12), ("-3", -3), ("0", 0), ("12.5", 12.5), ("12.50", 12.5), ("+79161234567", "+79161234567"), ("89161234567", 89161234567),
        ("1e3", "1e3"), ("5.", "5."), ("4111111111111111", "4111111111111111"), ("0.1234567890123456", "0.1234567890123456"), ("nan", "nan"), ("abc", "abc")])
    @pytest.mark.parametrize("others", [[], [[None], [""]], [[5], ["B2"]], [[True]]])
    def test_regression_nothing_is_lost_where_the_column_does_not_tell(self, text, value, others):
        t = Table('t', headers=['Any'], rows=[row[:] for row in others])
        t.append(t, '')
        keys = [text[:i] for i in range(1, len(text) + 1)]
        assert self.typed(t, *keys, delta=len(others)) == (value, type(value))

    def test_what_users_have_typed_tells_nothing_of_the_column(self):
        t = Table('t', headers=['Phone', 'Age'], rows=[])
        for number, (phone, age) in enumerate([("89161234567", "30"), ("+79161234567", "041"), ("002", "50")]):
            t.append(t, '')
            self.typed(t, phone, delta=number), self.typed(t, age, delta=number, cell=1)
        assert plain(t.rows) == [[89161234567, 30], ["+79161234567", "041"], ["002", 50]]

    def test_a_cleared_number_is_a_number_again(self):
        t = Table('t', headers=['Name', 'Age'], rows=[["Ann", 30]])
        assert self.typed(t, "3", "", "a", "", "4", "41", cell=1) == (41, int)

    def test_other_rows_tell_anew(self):
        t = Table('t', headers=['A'], rows=[[1]])
        assert self.typed(t, "007") == (7, int)
        t.rows = [["x"]]
        assert self.typed(t, "007") == ("007", str)
        t.rows[0][0] = "y"
        assert self.typed(t, "008") == ("008", str)

    def test_what_was_picked_from_a_list_stays_as_it_is(self):
        t = Table('t', headers=['N'], rows=[[1.5]])
        for value in 5, 2.5, None, [1, 2], True:
            assert self.typed(t, value) == (value, type(value))

    def test_writes_the_correct_row_and_column(self):
        t = Table('t', headers=['A', 'B'], rows=[[1, 2], [3, 4]])
        t.modify(t, {'delta': 1, 'cell': 1, 'value': '99'})
        assert plain(t.rows) == [[1, 2], [3, 99.0]]


# ──────────────────────────────────────────────────────────────────────── #
#  delete_table_row (non-persistent path)                                  #
# ──────────────────────────────────────────────────────────────────────── #

class TestDeleteTableRowNonPersistent:
    def test_deletes_a_list_of_selected_rows(self):
        t = Table('t', headers=['N'], rows=[[0], [1], [2]])
        t.value = [0, 2]
        t.delete(t, [0, 2])
        assert plain(t.rows) == [[1]]
        assert t.value == []

    def test_deletes_a_single_selected_row(self):
        t = Table('t', headers=['N'], rows=[[0], [1], [2]])
        t.value = 1
        t.delete(t, 1)
        assert plain(t.rows) == [[0], [2]]
        assert t.value is None

    def test_deletes_row_at_index_zero(self):
        """Row index 0 is falsy -- make sure it isn't mistaken for 'nothing
        selected' anywhere in the delete path."""
        t = Table('t', headers=['N'], rows=[[10], [20]])
        t.value = 0
        t.delete(t, 0)
        assert plain(t.rows) == [[20]]

    def test_none_value_is_a_noop(self):
        t = Table('t', headers=['N'], rows=[[0], [1]])
        t.delete(t, None)
        assert plain(t.rows) == [[0], [1]]

    def test_empty_list_value_is_a_noop(self):
        t = Table('t', headers=['N'], rows=[[0], [1]])
        t.delete(t, [])
        assert plain(t.rows) == [[0], [1]]

    def test_regression_delete_uses_the_argument_not_stale_table_value(self):
        """Regression: the guard used to check table.selected_list (i.e.
        table.value) instead of the `value` the handler was actually asked
        to delete. A caller that passes an explicit value while table.value
        is still None/stale (e.g. a standalone per-row delete icon with no
        separate select step) used to silently delete nothing at all."""
        t = Table('t', headers=['N'], rows=[[0], [1], [2]])
        assert t.value is None  # deliberately NOT synced with what we delete
        t.delete(t, [0, 1])
        assert plain(t.rows) == [[2]]

    def test_regression_delete_single_row_ignores_stale_table_value(self):
        t = Table('t', headers=['N'], rows=[[10], [20], [30]])
        assert t.value is None
        t.delete(t, 1)
        assert plain(t.rows) == [[10], [30]]


# ──────────────────────────────────────────────────────────────────────── #
#  append_table_row (non-persistent path)                                  #
# ──────────────────────────────────────────────────────────────────────── #

class TestAppendTableRowNonPersistent:
    def test_appends_a_row_of_nones_sized_to_headers(self):
        t = Table('t', headers=['A', 'B', 'C'], rows=[])
        new_row = t.append(t, '')
        assert new_row == [None, None, None]
        assert plain(t.rows) == [[None, None, None]]

    def test_appended_row_is_the_same_object_stored_in_rows(self):
        t = Table('t', headers=['A'], rows=[])
        new_row = t.append(t, '')
        new_row[0] = 'written directly'
        assert plain(t.rows) == [['written directly']]


# ──────────────────────────────────────────────────────────────────────── #
#  dataclass rows -- a row may be a dataclass instance instead of a list   #
#                                                                          #
#  A plain dataclass instance has no __getitem__/__setitem__ (`row[i]`     #
#  and `row[i] = v` both raise TypeError) and isn't iterable               #
#  (`zip(headers, row)` raises TypeError too), which broke cell editing    #
#  (accept_cell_value), compact_view, and emit() wherever they addressed   #
#  a row positionally.                                                    #
#                                                                          #
#  The fix does NOT convert a dataclass row into a list. `table.rows[i]`   #
#  must keep returning the exact object the caller put there --           #
#  reassigning `table.rows = [...]` after construction (the most common   #
#  way rows actually get set, e.g. from inside a `changed` handler) is     #
#  just as valid an entry point as the `rows=` constructor kwarg, and      #
#  code elsewhere may rely on attribute access on what it put in, e.g.    #
#  `table.rows[i].name`. Silently swapping that for a list -- whether      #
#  only at construction time, or by intercepting every `rows =`           #
#  reassignment -- would break exactly that expectation.                  #
#                                                                          #
#  Instead, row_values()/set_cell() dispatch on a row's real type at the   #
#  point a *position* (a cell index) needs translating to/from a          #
#  dataclass field, via dataclasses.fields() declaration order -- the     #
#  same order the caller is expected to keep in sync with `headers`,      #
#  exactly as a list row's cell order already must be.                    #
#                                                                          #
#  One known, accepted trade-off: the wire protocol (docs/protocol.md      #
#  §3.3) documents rows as "plain arrays ... not objects", but a           #
#  dataclass row is exactly that -- an object -- once toJson() gets to     #
#  it, same as before this fix. Converting rows only for the outgoing     #
#  JSON snapshot (leaving table.rows itself untouched) is possible via a   #
#  Table.__getstate__ override, but isn't done here -- see the writeup    #
#  accompanying this patch.                                               #
# ──────────────────────────────────────────────────────────────────────── #

@dataclass
class VideoRow:
    video: str
    duration: str
    owner: str


@dataclass(frozen=True)
class FrozenRow:
    name: str
    age: int = 0


class TestRowValues:
    """row_values() in isolation."""

    def test_list_row_passes_through_as_the_exact_same_object(self):
        row = ['Alice', 30]
        assert row_values(row) is row

    def test_dataclass_row_returns_field_values_in_declaration_order(self):
        row = VideoRow('a.mp4', '30 seconds', 'Admin')
        assert row_values(row) == ['a.mp4', '30 seconds', 'Admin']

    def test_changed_proxy_wrapped_dataclass_row_still_works(self):
        """The shape a *live* (reactive) table's row actually comes back as
        once the table's been claimed by a user -- see
        Unit.set_reactivity / TestTableDataclassRowsReactive below.
        dataclasses.is_dataclass() looks at type(obj), and type(a proxy)
        is ChangedProxy itself, not whatever it wraps, so row_values() has
        to unwrap first or it would never recognize this row at all."""
        row = ChangedProxy(VideoRow('a.mp4', '30 seconds', 'Admin'), None)
        assert row_values(row) == ['a.mp4', '30 seconds', 'Admin']


class TestSetCell:
    """set_cell() (aliased set_row_cell here, see the import comment) in
    isolation."""

    def test_list_row_sets_by_index_in_place(self):
        row = ['Alice', 30]
        set_row_cell(row, 1, 31)
        assert row == ['Alice', 31]

    def test_dataclass_row_sets_the_matching_field_by_position(self):
        row = VideoRow('a.mp4', '30 seconds', 'Admin')
        set_row_cell(row, 1, '99 seconds')
        assert row == VideoRow('a.mp4', '99 seconds', 'Admin')

    def test_frozen_dataclass_row_raises_like_python_normally_would(self):
        """Choosing a frozen dataclass as a row type is choosing
        immutability. set_cell doesn't quietly force the write through --
        unlike building a brand new blank row (_blank_dataclass_row
        below), this would be mutating a value the caller already handed
        the table -- so Python's own FrozenInstanceError is left to
        surface rather than swallowed or worked around."""
        row = FrozenRow('Alice', 30)
        with pytest.raises(FrozenInstanceError):
            set_row_cell(row, 1, 31)


class TestBlankRowHelpers:
    """_blank_dataclass_row() / _blank_row_like(), used by
    append_table_row's non-persistent branch."""

    def test_blank_dataclass_row_has_every_field_none(self):
        assert _blank_dataclass_row(VideoRow) == VideoRow(None, None, None)

    def test_blank_dataclass_row_works_even_for_a_frozen_class(self):
        """Bypasses __init__ (object.__new__ + object.__setattr__ per
        field) rather than calling `cls(...)`, so a frozen class -- or one
        with required, unvalidated-against-None fields -- still gets a
        blank placeholder instead of an error."""
        assert _blank_dataclass_row(FrozenRow) == FrozenRow(None, None)

    def test_matches_an_existing_dataclass_row(self):
        rows = [VideoRow('a.mp4', '30 seconds', 'Admin')]
        assert _blank_row_like(rows, 3) == VideoRow(None, None, None)

    def test_falls_back_to_a_list_for_list_rows(self):
        rows = [['a.mp4', '30 seconds', 'Admin']]
        assert _blank_row_like(rows, 3) == [None, None, None]

    def test_falls_back_to_a_list_when_rows_is_empty(self):
        """No existing row to infer a type from -- the classic
        [None, ...] default a plain table always got."""
        assert _blank_row_like([], 3) == [None, None, None]


class TestTableWithDataclassRows:
    """End to end, through the real Table object and the
    accept_cell_value/append_table_row/delete_table_row handlers -- the
    same call path a live UI edit goes through (see
    TestTableDataclassRowsReactive for the fully reactive version)."""

    def make_table(self, rows=None):
        return Table('t', headers=['Video', 'Duration', 'Owner'], rows=rows if rows is not None else [
            VideoRow('a.mp4', '30 seconds', 'Admin'),
            VideoRow('b.mp4', '37 seconds', 'Admin'),
        ])

    def test_rows_given_via_the_constructor_keep_being_that_dataclass(self):
        t = self.make_table()
        assert t.rows[0] == VideoRow('a.mp4', '30 seconds', 'Admin')
        assert t.rows[1] == VideoRow('b.mp4', '37 seconds', 'Admin')

    def test_reassigning_rows_after_construction_also_keeps_the_dataclass(self):
        """table.rows = [...] -- reassigning after the fact rather than
        passing rows= to the constructor -- is the most common way rows
        actually get set in practice (e.g. from inside a `changed`
        handler); it must behave the same way the constructor kwarg does."""
        t = self.make_table(rows=[])
        original = VideoRow('a.mp4', '30 seconds', 'Admin')
        t.rows = [original]
        assert t.rows[0] is original

    def test_cell_edit_mutates_the_dataclass_in_place_rather_than_replacing_it(self):
        t = self.make_table()
        original = t.rows[0]
        t.modify(t, {'delta': 0, 'cell': 1, 'value': '99 seconds'})
        assert t.rows[0] is original
        assert t.rows[0] == VideoRow('a.mp4', '99 seconds', 'Admin')
        assert t.rows[1] == VideoRow('b.mp4', '37 seconds', 'Admin')  # untouched

    def test_append_creates_a_blank_row_of_the_same_dataclass(self):
        t = self.make_table()
        new_row = t.append(t, '')
        assert new_row == VideoRow(None, None, None)
        assert t.rows[-1] is new_row

    def test_append_on_an_empty_dataclass_table_falls_back_to_a_list(self):
        t = self.make_table(rows=[])
        new_row = t.append(t, '')
        assert new_row == [None, None, None]

    def test_delete_still_works_on_dataclass_rows(self):
        t = self.make_table()
        second = t.rows[1]
        t.delete(t, 0)
        assert len(t.rows) == 1
        assert t.rows[0] is second

    def test_compact_view_reads_dataclass_rows_correctly(self):
        t = self.make_table()
        assert t.compact_view == (
            't : Video: a.mp4,Duration: 30 seconds,Owner: Admin;'
            'Video: b.mp4,Duration: 37 seconds,Owner: Admin'
        )

    def test_mixed_list_and_dataclass_rows_both_edit_correctly(self):
        """Not a recommended pattern, but shouldn't crash: row_values/
        set_cell dispatch per-row, independent of what any other row is."""
        t = self.make_table(rows=[
            ['plain.mp4', '10 seconds', 'Guest'],
            VideoRow('a.mp4', '30 seconds', 'Admin'),
        ])
        t.modify(t, {'delta': 0, 'cell': 1, 'value': '11 seconds'})
        t.modify(t, {'delta': 1, 'cell': 1, 'value': '31 seconds'})
        assert t.rows[0] == ['plain.mp4', '11 seconds', 'Guest']
        assert t.rows[1] == VideoRow('a.mp4', '31 seconds', 'Admin')

    def test_json_still_encodes_a_dataclass_row_as_an_object_not_an_array(self):
        """Pinning down the known trade-off explicitly (see the section
        docstring above) rather than leaving it an unstated side effect:
        if a table's rows are dataclass instances, the default web
        client -- which expects rows "as plain arrays ... not objects"
        (docs/protocol.md §3.3) -- won't render them correctly. Prefer
        list rows, or convert to one right before handing rows to a
        Table, when that client matters."""
        t = self.make_table(rows=[VideoRow('a.mp4', '30 seconds', 'Admin')])
        encoded = json.loads(toJson(t))
        assert encoded['rows'] == [{'video': 'a.mp4', 'duration': '30 seconds', 'owner': 'Admin'}]


class TestTableDataclassRowsReactive:
    """The path an actual live UI edit takes: once a table is claimed by a
    user (Unit.set_reactivity), table.rows and its items come back
    ChangedProxy-wrapped -- dataclass rows need to work through that
    wrapper too, not just when accessed directly, and edits still need to
    reach User.register_changed_unit so the client gets updated."""

    def test_cell_edit_through_a_reactive_table_marks_changed(self, fake_user):
        t = Table('t', headers=['Video', 'Duration', 'Owner'], rows=[
            VideoRow('a.mp4', '30 seconds', 'Admin'),
        ])
        t.set_reactivity(fake_user)
        assert isinstance(t.rows, ChangedProxy)
        assert isinstance(t.rows[0], ChangedProxy)

        t.modify(t, {'delta': 0, 'cell': 1, 'value': '99 seconds'})

        assert t.rows[0]._obj == VideoRow('a.mp4', '99 seconds', 'Admin')
        assert fake_user.calls  # a change notification fired

# ──────────────────────────────────────────────────────────────────────── #
#  dataclass rows surviving persist=True save/restore                      #
#                                                                          #
#  persist.py saves/restores plain JSON (see docs/... on why: security,   #
#  human-readable storage, resilience to schema drift across deploys --   #
#  not something this feature reopens). Its _rebuild_value only ever      #
#  reconstructs *Unit* instances, matched by saved id -- an arbitrary     #
#  dataclass row isn't a Unit and has no id, so on its own it comes back  #
#  as whatever plain dict its fields happened to look like, indistin-      #
#  guishable from an ordinary dict. Table carries an optional _row_type    #
#  (explicit `row_type=`, or inferred from an example row) and a          #
#  _after_persist_restore() hook that persist.py's _smart_apply_dict      #
#  calls, generically, on any restored unit that defines it -- Table      #
#  uses it to turn each restored dict back into a real row_type           #
#  instance. No row_type available? Rows stay plain dicts, but            #
#  row_values()/set_cell() (see above) already handle those safely, so    #
#  editing one is never the silent, wrong-field-updated corruption it     #
#  was before this section's fix -- just permanently a dict instead of    #
#  the original dataclass.                                                #
# ──────────────────────────────────────────────────────────────────────── #

class TestInferRowType:
    """_infer_row_type() in isolation."""

    def test_infers_from_the_first_dataclass_row(self):
        assert _infer_row_type([VideoRow('a.mp4', '30 seconds', 'Admin')]) is VideoRow

    def test_none_for_list_rows(self):
        assert _infer_row_type([['a.mp4', '30 seconds', 'Admin']]) is None

    def test_none_for_empty_rows(self):
        assert _infer_row_type([]) is None


class TestDataclassFromDict:
    """_dataclass_from_dict() in isolation -- the reconstruction
    _after_persist_restore applies to each restored row dict."""

    def test_rebuilds_a_matching_instance(self):
        saved = {'video': 'a.mp4', 'duration': '30 seconds', 'owner': 'Admin'}
        assert _dataclass_from_dict(VideoRow, saved) == VideoRow('a.mp4', '30 seconds', 'Admin')

    def test_works_for_a_frozen_class(self):
        """Bypasses __init__, same as _blank_dataclass_row -- old saved
        data isn't re-validated through __post_init__, and a frozen
        class's __setattr__ override doesn't get in the way."""
        assert _dataclass_from_dict(FrozenRow, {'name': 'Alice', 'age': 30}) == FrozenRow('Alice', 30)

    def test_a_field_added_to_the_class_since_saving_reads_back_none(self):
        @dataclass
        class RowV2:
            name: str
            age: int
            email: str  # added after some rows were already saved

        assert _dataclass_from_dict(RowV2, {'name': 'Carol', 'age': 50}) == RowV2('Carol', 50, None)

    def test_a_field_removed_from_the_class_since_saving_is_ignored(self):
        @dataclass
        class RowV1:
            name: str
            age: int

        saved = {'name': 'Bob', 'age': 40, 'legacy_field': 'no longer a field'}
        assert _dataclass_from_dict(RowV1, saved) == RowV1('Bob', 40)


@dataclass
class Item:
    code: str
    count: "int | None"
    price: float
    size: "Unknown" = None      # noqa: F821 -- a name that is not there: nothing is known of the fields then


class TestTypesOfDataclassFields:
    """What is typed in a cell of a dataclass row is of the type that its field is declared with."""

    def typed(self, row_type, text):
        t = Table('t', headers=['Code', 'Count', 'Price'], rows=[], row_type=row_type)
        t.rows.append(row_type(None, None, None))
        for cell in range(3):
            t.modify(t, {'delta': 0, 'cell': cell, 'value': text})
        return [(value, type(value)) for value in row_values(t.rows[0])[:3]]

    def test_a_declared_field(self):
        @dataclass
        class Good:
            kind: ClassVar[int] = 1         # it is no field
            code: str
            count: "int | None"
            price: Optional[float]

        assert self.typed(Good, "007") == [("007", str), (7, int), (7.0, float)]
        assert self.typed(Good, "12") == [("12", str), (12, int), (12.0, float)]

    def test_a_declaration_that_can_not_be_read(self):
        assert self.typed(Item, "007") == [("007", str)] * 3
        assert self.typed(Item, "12") == [(12, int)] * 3

    def test_rows_that_came_back_as_dicts(self):
        t = Table('t', headers=['Code', 'Count', 'Price'], rows=[{'code': 'A1', 'count': 5, 'price': 1.5}])
        for cell in range(3):
            t.modify(t, {'delta': 0, 'cell': cell, 'value': '007'})
        assert t.rows[0] == {'code': '007', 'count': 7, 'price': 7.0}


class TestTableRowType:
    """Table's optional row_type -- explicit, or inferred at construction
    -- stored as the private _row_type (never sent to the client)."""

    def test_explicit_row_type_is_kept(self):
        t = Table('t', headers=['Video', 'Duration', 'Owner'], rows=[], row_type=VideoRow)
        assert t._row_type is VideoRow

    def test_row_type_is_inferred_from_an_example_row_when_not_given(self):
        t = Table('t', headers=['Video', 'Duration', 'Owner'], rows=[
            VideoRow('a.mp4', '30 seconds', 'Admin'),
        ])
        assert t._row_type is VideoRow

    def test_row_type_is_none_for_an_empty_table_with_no_hint(self):
        t = Table('t', headers=['Video', 'Duration', 'Owner'], rows=[])
        assert t._row_type is None

    def test_row_type_is_none_for_plain_list_rows(self):
        t = Table('t', headers=['A'], rows=[['x']])
        assert t._row_type is None

    def test_row_type_is_not_sent_to_the_client(self):
        """Leading underscore -> Unit.__getstate__ (n[0] != '_') skips it;
        a Python class reference is meaningless to the JS client anyway."""
        t = Table('t', headers=['Video', 'Duration', 'Owner'], rows=[
            VideoRow('a.mp4', '30 seconds', 'Admin'),
        ])
        assert '_row_type' not in t.__getstate__()
        assert 'row_type' not in t.__getstate__()


class TestAfterPersistRestore:
    """Table._after_persist_restore() -- called directly here; see
    TestFullPersistRoundTrip below for the same thing exercised through
    persist.py's real _json_ready/_smart_apply_dict."""

    def test_wraps_restored_dicts_back_into_row_type(self):
        t = Table('t', headers=['Video', 'Duration', 'Owner'], rows=[], row_type=VideoRow)
        object.__setattr__(t, 'rows', [{'video': 'a.mp4', 'duration': '30 seconds', 'owner': 'Admin'}])
        t._after_persist_restore()
        assert t.rows == [VideoRow('a.mp4', '30 seconds', 'Admin')]

    def test_a_dataclass_row_is_left_alone(self):
        """Nothing to do if restore never touched rows (or a mixed table
        already has real instances sitting next to dicts) -- only actual
        dicts get converted."""
        t = Table('t', headers=['Video', 'Duration', 'Owner'], rows=[
            VideoRow('a.mp4', '30 seconds', 'Admin'),
        ], row_type=VideoRow)
        t._after_persist_restore()
        assert t.rows == [VideoRow('a.mp4', '30 seconds', 'Admin')]

    def test_no_row_type_leaves_dicts_as_dicts(self):
        t = Table('t', headers=['Video', 'Duration', 'Owner'], rows=[])
        object.__setattr__(t, 'rows', [{'video': 'a.mp4', 'duration': '30 seconds', 'owner': 'Admin'}])
        t._after_persist_restore()
        assert t.rows == [{'video': 'a.mp4', 'duration': '30 seconds', 'owner': 'Admin'}]

    def test_empty_rows_is_a_cheap_no_op(self):
        t = Table('t', headers=['Video', 'Duration', 'Owner'], rows=[], row_type=VideoRow)
        t._after_persist_restore()  # must not raise
        assert t.rows == []


class TestFullPersistRoundTrip:
    """End to end, through persist.py's real _json_ready/_smart_apply_dict
    (exactly what save_changed/restore_screen call) -- not just
    _after_persist_restore in isolation."""

    def test_dataclass_row_survives_a_save_restore_cycle_with_row_type(self):
        # "Before restart": the table has grown to two rows during the session.
        t = Table('t', persist=True, headers=['Video', 'Duration', 'Owner'], rows=[
            VideoRow('a.mp4', '30 seconds', 'Admin'),
            VideoRow('b.mp4', '37 seconds', 'Admin'),
        ])
        dumped = json.dumps(_json_ready(t.__getstate__(), parents={}, shared_roots=set(), screen_name='test'))

        # "After restart": the screen module re-runs the same Table(...)
        # call it always does, seeded with just the one example row -- 
        # row_type infers the same way it did the first time, from that
        # seed row, before persisted data (both saved rows) is overlaid.
        restored = Table('t', headers=['Video', 'Duration', 'Owner'], rows=[
            VideoRow('a.mp4', '30 seconds', 'Admin'),
        ])
        _smart_apply_dict(restored, json.loads(dumped), unit_map={})

        assert restored.rows == [
            VideoRow('a.mp4', '30 seconds', 'Admin'),
            VideoRow('b.mp4', '37 seconds', 'Admin'),
        ]

    def test_editing_a_restored_row_updates_the_right_field(self):
        t = Table('t', persist=True, headers=['Video', 'Duration', 'Owner'], rows=[
            VideoRow('a.mp4', '30 seconds', 'Admin'),
        ])
        dumped = json.dumps(_json_ready(t.__getstate__(), parents={}, shared_roots=set(), screen_name='test'))
        restored = Table('t', headers=['Video', 'Duration', 'Owner'], rows=[
            VideoRow('a.mp4', '30 seconds', 'Admin'),
        ])
        _smart_apply_dict(restored, json.loads(dumped), unit_map={})

        restored.modify(restored, {'delta': 0, 'cell': 1, 'value': '99 seconds'})

        assert restored.rows[0] == VideoRow('a.mp4', '99 seconds', 'Admin')

    def test_without_row_type_editing_a_restored_row_stays_safe(self):
        """The floor this fix guarantees even when full type restoration
        isn't possible: no row_type declared, no example row to infer one
        from -- but still no silent corruption on edit (the bug this
        whole section exists to fix)."""
        t = Table('t', persist=True, headers=['Video', 'Duration', 'Owner'], rows=[])
        saved_state = {'rows': [{'video': 'a.mp4', 'duration': '30 seconds', 'owner': 'Admin'}]}
        _smart_apply_dict(t, saved_state, unit_map={})

        t.modify(t, {'delta': 0, 'cell': 1, 'value': '99 seconds'})

        assert t.rows[0] == {'video': 'a.mp4', 'duration': '99 seconds', 'owner': 'Admin'}

    def test_explicit_row_type_reconstructs_a_table_that_started_empty(self):
        """The common real-world shape for a persisted, accumulating table:
        the screen defines it empty and lets `append`/persist populate it
        over time, so there's never a live example row to infer from --
        row_type has to be explicit here."""
        saved_state = {'rows': [{'video': 'a.mp4', 'duration': '30 seconds', 'owner': 'Admin'}]}
        t = Table('t', persist=True, headers=['Video', 'Duration', 'Owner'], rows=[], row_type=VideoRow)

        _smart_apply_dict(t, saved_state, unit_map={})

        assert t.rows == [VideoRow('a.mp4', '30 seconds', 'Admin')]


# ──────────────────────────────────────────────────────────────────────── #
#  PandaTable / panda-backed Table                                         #
# ──────────────────────────────────────────────────────────────────────── #

def make_df():
    return pd.DataFrame({'name': ['Alice', 'Bob', 'Carol'], 'age': [30, 40, 50]})


class TestPandaTableConstruction:
    def test_headers_default_to_prettified_column_names(self):
        df = pd.DataFrame({'first_name': ['Alice']})
        t = Table('t', panda=df)
        assert t.headers == ['First name']

    def test_fix_headers_false_keeps_raw_column_names(self):
        df = pd.DataFrame({'first_name': ['Alice']})
        t = PandaTable('t', panda=df, fix_headers=False)
        assert t.headers == ['first_name']

    def test_rows_mirror_the_dataframe(self):
        t = Table('t', panda=make_df())
        assert plain(t.rows) == [['Alice', 30], ['Bob', 40], ['Carol', 50]]

    def test_panda_property_returns_the_live_dataframe(self):
        df = make_df()
        t = Table('t', panda=df)
        assert t.panda is df

    def test_missing_panda_argument_raises(self):
        with pytest.raises(Exception):
            PandaTable('t')

    def test_edit_true_by_default_wires_panda_row_handlers(self):
        t = Table('t', panda=make_df())
        assert t.delete is delete_panda_row
        assert t.append is append_panda_row
        assert t.modify is accept_panda_cell

    def test_type_is_table(self):
        t = Table('t', panda=make_df())
        assert t.type == 'table'


class TestDeletePandaRow:
    def test_deletes_a_single_row_by_position(self):
        t = Table('t', panda=make_df())
        t.delete(t, 1)
        assert plain(t.rows) == [['Alice', 30], ['Carol', 50]]
        assert list(t.panda['name']) == ['Alice', 'Carol']

    def test_deletes_multiple_rows(self):
        t = Table('t', panda=make_df())
        t.delete(t, [0, 2])
        assert plain(t.rows) == [['Bob', 40]]

    def test_out_of_range_index_raises_value_error(self):
        t = Table('t', panda=make_df())
        with pytest.raises(ValueError):
            t.delete(t, 99)

    def test_several_rows_go_all_or_none(self):
        t = Table('t', panda=make_df())
        with pytest.raises(ValueError):
            t.delete(t, [2, 99, 0])
        assert list(t.panda['name']) == [row[0] for row in t.rows] == ['Alice', 'Bob', 'Carol']

    def test_regression_append_after_delete_does_not_corrupt_existing_row(self):
        """Regression: deleting a row used to leave the DataFrame's index
        non-contiguous (reset_index was commented out); the next append
        (`df.loc[len(df)] = new_row`) could then collide with an existing
        label and silently overwrite that row's data instead of adding a
        new one. This is the exact Alice/Bob/Carol scenario that surfaced
        the bug."""
        t = Table('t', panda=make_df())
        t.delete(t, 1)  # remove Bob (the middle row)
        t.append(t, '')
        assert len(t.panda) == 3
        assert list(t.panda['name'].iloc[:2]) == ['Alice', 'Carol']
        # the new row is blank: None in an object column, NaN in the string dtype of pandas 3
        assert pd.isna(t.panda['name'].iloc[2])
        assert list(t.panda.index) == [0, 1, 2]  # contiguous again

    def test_regression_reset_index_does_not_leave_a_stray_index_column(self):
        """reset_index(drop=True, ...) matters: without drop=True, pandas
        inserts the old index as a brand-new 'index' column, which would
        silently shift every column position relative to `self.headers`
        (accept_panda_cell addresses cells positionally)."""
        t = Table('t', panda=make_df())
        t.delete(t, 0)
        assert list(t.panda.columns) == ['name', 'age']

    def test_multiple_delete_append_cycles_preserve_row_count_and_data(self):
        t = Table('t', panda=make_df())
        t.delete(t, 0)                         # -> Bob, Carol
        t.append(t, '')                        # -> Bob, Carol, None
        t.modify(t, {'delta': 2, 'cell': 0, 'value': 'Dave'})
        t.delete(t, 1)                         # remove Carol -> Bob, Dave
        assert list(t.panda['name']) == ['Bob', 'Dave']
        assert len(t.panda) == 2


class TestAcceptPandaCell:
    def test_updates_dataframe_and_rows_together(self):
        t = Table('t', panda=make_df())
        t.modify(t, {'delta': 0, 'cell': 1, 'value': '99'})
        assert t.panda.iat[0, 1] == 99.0
        assert plain(t.rows)[0] == ['Alice', 99.0]

    def test_regression_a_code_stays_a_code(self):
        t = Table('t', panda=pd.DataFrame({'code': ['A1', '003'], 'n': [1, 2], 'x': [1.5, 2.5]}))
        for cell, value in enumerate(('007', '42', '3')):
            t.modify(t, {'delta': 0, 'cell': cell, 'value': value})
        assert plain(t.rows)[0] == ['007', 42, 3.0] == t.panda.iloc[0].tolist()
        assert [str(kind) for kind in t.panda.dtypes[1:]] == ['int64', 'float64']

    def test_bool_value_not_coerced(self):
        df = pd.DataFrame({'active': [False, False]})
        t = Table('t', panda=df)
        t.modify(t, {'delta': 0, 'cell': 0, 'value': True})
        assert bool(t.panda.iat[0, 0]) is True


class TestAppendPandaRow:
    def test_appends_a_row_of_nones_to_both_dataframe_and_rows(self):
        t = Table('t', panda=make_df())
        new_row = t.append(t, '')
        assert new_row == [None, None]
        assert len(t.panda) == 4
        assert plain(t.rows)[-1] == [None, None]


# ──────────────────────────────────────────────────────────────────────── #
#  Table -- persistent (id=...), unlinked                                  #
# ──────────────────────────────────────────────────────────────────────── #

def set_cell(table, delta, cell, value):
    """Write a cell the way a page does: through `modify` (see the module docstring)."""
    table.modify(table, {'delta': delta, 'cell': cell, 'value': value, 'id': None})


class TestTablePersistentBasic:
    def test_construction_wires_the_db_and_get_handler(self, memdb):
        t = Table('People', id='People', fields={'name': str, 'age': int})
        assert hasattr(t, 'id')
        assert t.get is get_chunk
        assert t.filter is False       # no link -> filter defaults off
        assert t.ids is False
        assert t.search == ''

    def test_get_chunk_rejects_non_int_value_instead_of_crashing(self, memdb):
        """`get` is reachable directly over the wire with whatever value a
        (possibly custom) client sends. A non-int value used to reach
        Dblist.get_delta_chunk() unchecked and raise TypeError there,
        which -- since get_chunk is exactly the handler the WebSocket
        message-processing loop calls -- crashed the whole request instead
        of producing the graceful Error every other bad client message
        gets (unknown path, unsupported event, ...)."""
        from unisi.common import Message
        t = Table('People', id='People', fields={'name': str, 'age': int})
        for bad in (None, "0", 1.5, True, [0]):
            result = get_chunk(t, bad)
            assert isinstance(result, Message) and result.type == 'error'

    def test_headers_auto_generated_from_fields_when_not_given(self, memdb):
        t = Table('People', id='People', fields={'name': str, 'age': int})
        assert t.headers == ['Name', 'Age']

    def test_explicit_headers_are_kept(self, memdb):
        t = Table('People', id='People', fields={'name': str}, headers=['Full Name'])
        assert t.headers == ['Full Name']

    def test_raises_without_a_configured_db(self, fake_user):
        assert Unishare.db is None
        with pytest.raises(AssertionError):
            Table('People', id='People', fields={'name': str})

    def test_ids_option_without_persistence_is_rejected(self):
        with pytest.raises(ValueError):
            Table('t', ids=True)

    def test_append_then_modify_then_read_round_trips(self, memdb):
        t = Table('People', id='People', fields={'name': str, 'age': int})
        new_row = t.append(t, '')
        assert new_row[-1] is not None  # got a real DB id
        set_cell(t, 0, 0, 'Alice')
        set_cell(t, 0, 1, '30')
        assert plain(t.rows) == [['Alice', 30.0, new_row[-1]]]

    @pytest.mark.parametrize('typed', ['007', '+79161234567', '1e3', 'nan', '1_000', ' 5 ', ''])
    def test_regression_a_text_is_stored_as_it_was_typed(self, memdb, fake_user, typed):
        """All that Python takes for a number became one: '007' was 7.0, a phone lost its plus, 'nan' its value."""
        t = Table('People', id='People', fields={'name': str})
        t.rows.extend([['a'], ['b']])
        set_cell(t, 0, 0, typed)
        fake_user.handlers[(t, 'search')](t, 'b')
        set_cell(t, 0, 0, typed)
        assert [row[0] for row in t.rows] == [typed]
        assert [row[0] for row in t.rows.dbtable.list] == [row[0] for row in t.rows.dbtable.read_rows()] == [typed] * 2

    def test_a_number_goes_to_a_column_of_numbers(self, memdb, fake_user):
        t = Table('People', id='People', fields={'age': int, 'size': float, 'fit': bool})
        t.append(t, '')
        for cell, typed in enumerate(['12', '1.50', True]):
            set_cell(t, 0, cell, typed)
        assert t.rows[0] == [12, 1.5, True, 1] and [type(v) for v in t.rows[0]] == [int, float, bool, int]
        fake_user.handlers[(t, 'search')](t, '12')
        message = {'delta': 0, 'cell': 0, 'value': '007'}
        t.modify(t, message)
        assert t.rows[0][0] == 7 and type(t.rows[0][0]) is int
        assert message['value'] == 7                    # what a handler of the app goes on with

    def test_delete_removes_the_persisted_row(self, memdb):
        t = Table('People', id='People', fields={'name': str})
        t.append(t, '')
        t.append(t, '')
        t.value = 0
        t.delete(t, 0)
        assert len(list(t.rows)) == 1

    def test_search_handler_is_registered_via_unishare_handle(self, memdb, fake_user):
        t = Table('People', id='People', fields={'name': str})
        assert (t, 'search') in fake_user.handlers

    def test_search_filters_rows_and_clears_selection(self, memdb, fake_user):
        t = Table('People', id='People', fields={'name': str})
        t.append(t, ''); set_cell(t, 0, 0, 'Alice')
        t.append(t, ''); set_cell(t, 1, 0, 'Bob')
        t.value = [0, 1]

        search_handler = fake_user.handlers[(t, 'search')]
        search_handler(t, 'Ali')

        assert [row[0] for row in t.rows] == ['Alice']
        assert t.value == []  # clean_selection() ran

    def test_clearing_search_restores_full_list(self, memdb, fake_user):
        t = Table('People', id='People', fields={'name': str})
        t.append(t, ''); set_cell(t, 0, 0, 'Alice')
        t.append(t, ''); set_cell(t, 1, 0, 'Bob')

        search_handler = fake_user.handlers[(t, 'search')]
        search_handler(t, 'Ali')
        search_handler(t, '')

        assert sorted(row[0] for row in t.rows) == ['Alice', 'Bob']

    def test_regression_after_a_search_the_table_has_the_rows_of_the_others(self, memdb, fake_user):
        """An empty search made a second list of the rows: what others changed did not come into it."""
        mine, others = (Table('People', id='People', fields={'name': str}) for _ in range(2))
        mine.rows.extend([['Alice'], ['Bob']])

        search_handler = fake_user.handlers[(mine, 'search')]
        search_handler(mine, 'Ali')
        search_handler(mine, '')
        set_cell(others, 1, 0, 'Bobby')

        assert mine.rows is others.rows
        assert [row[0] for row in mine.rows.__getstate__()['data']] == ['Alice', 'Bobby']

    def test_get_chunk_returns_a_delta_update_payload(self, memdb):
        t = Table('People', id='People', fields={'name': str})
        t.append(t, ''); set_cell(t, 0, 0, 'Alice')
        t.append(t, ''); set_cell(t, 1, 0, 'Bob')
        chunk = t.get(t, 0)
        assert chunk['update'] == 'updates'
        assert 'index' in chunk and 'data' in chunk

    def test_is_base_table_list_true_for_the_unfiltered_full_list(self, memdb):
        t = Table('People', id='People', fields={'name': str})
        assert t.is_base_table_list is True

    def test_link_to_a_non_persistent_table_raises(self, memdb):
        not_persistent = Table('t')  # no id= -> not persistent
        with pytest.raises(AttributeError):
            Table('Orders', id='Orders', fields={'item': str}, link=not_persistent)


class TestCalcHeaders:
    def test_plain_persistent_table_has_no_id_column(self, memdb):
        t = Table('People', id='People', fields={'name': str})
        assert t.headers == ['Name']

    def test_ids_true_appends_id_column(self, memdb):
        t = Table('People', id='People', fields={'name': str}, ids=True)
        assert t.headers == ['Name', 'ID']

    def test_filter_true_without_ids_appends_excluded_id_marker(self, memdb):
        t = Table('People', id='People', fields={'name': str}, filter=True)
        from unisi.tables import exclude_mark
        assert t.headers == ['Name', exclude_mark + 'ID']

    def test_ids_true_takes_priority_over_filter_exclude_marker(self, memdb):
        t = Table('People', id='People', fields={'name': str}, ids=True, filter=True)
        assert 'ID' in t.headers
        from unisi.tables import exclude_mark
        assert exclude_mark + 'ID' not in t.headers

    def test_recalculating_headers_is_idempotent_for_a_plain_table(self, memdb):
        t = Table('People', id='People', fields={'name': str})
        before = t.headers[:]
        t.calc_headers()
        assert t.headers == before

    def test_regression_filter_true_without_a_link_does_not_crash(self, memdb):
        """Regression: calc_headers()'s relation-header step unconditionally
        read self.link whenever self.filter was truthy, but self.link only
        ever gets set when the table was built with link=... . A table
        built with an explicit filter=True and no link= crashed with
        AttributeError as soon as __init__ called calc_headers()."""
        from unisi.tables import exclude_mark
        t = Table('People', id='People', fields={'name': str}, filter=True)
        assert t.headers == ['Name', exclude_mark + 'ID']

    def test_ids_true_on_a_linked_table_appends_a_relation_id_column_too(self, memdb):
        users = Table('Users', id='Users', fields={'name': str})
        orders = Table('Orders', id='Orders', fields={'item': str},
                        link=[users, {'qty': int}], ids=True)
        from unisi.tables import relation_mark
        assert 'ID' in orders.headers
        assert relation_mark + 'ID' in orders.headers


# ──────────────────────────────────────────────────────────────────────── #
#  Table -- persistent, linked (many-to-one)                               #
# ──────────────────────────────────────────────────────────────────────── #

def make_users(memdb, names):
    users = Table('Users', id='Users', fields={'name': str})
    for i, name in enumerate(names):
        users.append(users, '')
        set_cell(users, i, 0, name)
    return users


class TestTableLinkedManyToOne:
    def test_link_is_empty_rel_fields_dict(self, memdb):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=users)
        assert orders.link == {}

    def test_regression_bare_table_link_still_routes_to_fk_not_junction(self, memdb):
        """Companion to TestTableLinkedManyToMany's empty-payload-dict
        regression test below: confirms the fix (deciding many_to_one from
        isinstance(self.link, (list, tuple)) instead of `not prop_types`)
        didn't flip the plain link=users shorthand the other way -- it
        must still produce the link_id FK column, not a junction table."""
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=users)

        _link_table, _rel_field_names, rel_name = orders.rows.link
        assert rel_name is None  # None marks many-to-one, a string would mark a junction
        assert 'link_id' in orders.rows.dbtable.table_fields

    def test_filter_defaults_true_and_headers_include_link_id_and_excluded_id(self, memdb):
        from unisi.tables import exclude_mark
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=users)
        assert orders.filter is True
        assert orders.headers == ['Item', 'Link id', exclude_mark + 'ID']

    def test_registers_changed_handler_on_the_link_table(self, memdb, fake_user):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=users)
        assert (users, 'changed') in fake_user.handlers
        assert (orders, 'filter') in fake_user.handlers
        assert (orders, 'changed') in fake_user.handlers

    def test_no_master_selected_means_no_child_rows(self, memdb):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=users)
        assert list(orders.rows) == []

    def test_selecting_a_master_row_filters_to_its_children(self, memdb):
        users = make_users(memdb, ['Alice', 'Bob'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=users)
        orders.append(orders, '')  # unlinked, nobody selected yet
        set_cell(orders, 0, 0, 'Unlinked')

        users.value = 0  # select Alice
        orders.__link_table_selection_changed__(users, 0)
        orders.append(orders, '')
        set_cell(orders, 0, 0, 'Widget')  # position 0 of the now-filtered view

        assert [row[0] for row in orders.rows] == ['Widget']

    def test_append_while_master_selected_stamps_the_fk(self, memdb):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=users)
        users.value = 0
        orders.__link_table_selection_changed__(users, 0)

        new_row = orders.append(orders, '')
        link_id_col = orders.rows.dbtable.node_columns.index(orders.rows.dbtable.LINK_ID)
        assert new_row[link_id_col] == users.rows[0][-1]

    def test_append_with_no_master_selected_leaves_fk_unset(self, memdb):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=users)
        new_row = orders.append(orders, '')
        link_id_col = orders.rows.dbtable.node_columns.index(orders.rows.dbtable.LINK_ID)
        assert new_row[link_id_col] is None

    def test_delete_clears_the_fk_rather_than_removing_the_row(self, memdb, fake_user):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=users)
        users.value = 0
        orders.__link_table_selection_changed__(users, 0)
        orders.append(orders, '')

        orders.value = 0
        orders.delete(orders, 0)

        assert list(orders.rows) == []  # no longer shows for Alice
        filter_handler = fake_user.handlers[(orders, 'filter')]
        filter_handler(orders, False)
        assert len(list(orders.rows)) == 1  # the order itself still exists, just unlinked

    def test_switching_filter_off_shows_full_list_and_linked_row_position_as_value(self, memdb, fake_user):
        """`Table.value` indexes by *position* in the base list (matching
        Dblist/iiid, same as everywhere else .value is used), not by the
        linked row's raw DB id. This test used to assert
        `orders.value == [alice_order[-1]]` (i.e. == [1], alice_order's own
        id) -- which happened to be wrong even in this simple scenario:
        alice_order is the first row ever inserted (id=1) but that's a
        different number from its position (0). Asserting on the id would
        tell a client to highlight position 1 (another_order, unlinked)
        instead of position 0 (Alice's own order). See
        test_regression_filter_false_value_uses_position_not_raw_id below
        for a version where id and position diverge much more clearly.
        """
        users = make_users(memdb, ['Alice', 'Bob'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=users)
        users.value = 0
        orders.__link_table_selection_changed__(users, 0)
        alice_order = orders.append(orders, '')

        users.value = None
        orders.__link_table_selection_changed__(users, None)
        another_order = orders.append(orders, '')  # unlinked

        users.value = 0
        orders.__link_table_selection_changed__(users, 0)
        filter_handler = fake_user.handlers[(orders, 'filter')]
        filter_handler(orders, False)

        assert orders.filter is False
        assert len(list(orders.rows)) == 2  # base/full list, not filtered
        assert orders.value == [0]  # position of alice_order in that list
        assert orders.rows[0][-1] == alice_order[-1]  # position 0 really is Alice's order

    def test_regression_filter_false_value_uses_position_not_raw_id(self, memdb, fake_user):
        """
        Regression: link_table_selection_changed's filter=False branch used
        to set self.value directly to each linked row's raw DB id
        (link_rows[i][-1]) instead of its position in the base list that
        self.value is actually interpreted against everywhere else (client
        iiid matching, this same function's own `if lstvalue:` branch a few
        lines up). id and position only coincide for a table that's never
        had a row deleted -- this test forces a gap so the two clearly
        diverge, proving the fix (Dbtable.index_of_id) rather than an
        accidental off-by-nothing.
        """
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=users)
        users.value = 0
        orders.__link_table_selection_changed__(users, 0)

        doomed = orders.append(orders, '')       # id=1, deleted below -> opens a gap
        alice_order = orders.append(orders, '')  # id=2, ends up at position 0 after the delete

        orders.rows.dbtable.delete_row(doomed[-1])

        filter_handler = fake_user.handlers[(orders, 'filter')]
        filter_handler(orders, False)

        assert list(orders.rows) == [alice_order]  # the only row left at all
        assert orders.value == [0]                  # position, not alice_order[-1] (== 2)

    def test_changed_selection_sets_fk_when_editing_and_unfiltered(self, memdb, fake_user):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=users)
        orders.editing = True
        orders.append(orders, '')  # created with nobody selected -> unlinked
        set_cell(orders, 0, 0, 'Widget')

        users.value = 0
        orders.__link_table_selection_changed__(users, 0)
        filter_handler = fake_user.handlers[(orders, 'filter')]
        filter_handler(orders, False)  # unfiltered, so selecting a row means "link it"

        changed_handler = fake_user.handlers[(orders, 'changed')]
        orders.value = None
        changed_handler(orders, 0)  # select order at position 0 -> links it to Alice

        filter_handler(orders, True)  # switch back to Alice's filtered view
        assert [row[0] for row in orders.rows] == ['Widget']

    def test_changed_deselection_clears_the_fk(self, memdb, fake_user):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=users)
        orders.editing = True
        users.value = 0
        orders.__link_table_selection_changed__(users, 0)
        orders.append(orders, '')  # linked to Alice immediately
        set_cell(orders, 0, 0, 'Widget')

        filter_handler = fake_user.handlers[(orders, 'filter')]
        filter_handler(orders, False)
        changed_handler = fake_user.handlers[(orders, 'changed')]
        orders.value = 0             # currently selected (linked) row
        changed_handler(orders, None)  # deselect -> clears the fk

        filter_handler(orders, True)
        assert list(orders.rows) == []  # no longer shows for Alice

    def test_search_on_a_linked_table_delegates_to_the_link_refresh(self, memdb, fake_user):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=users)
        users.value = 0
        orders.__link_table_selection_changed__(users, 0)
        orders.append(orders, '')
        set_cell(orders, 0, 0, 'Widget')
        orders.append(orders, '')
        set_cell(orders, 1, 0, 'Gadget')

        search_handler = fake_user.handlers[(orders, 'search')]
        search_handler(orders, 'Widg')

        assert [row[0] for row in orders.rows] == ['Widget']

    def test_search_while_unfiltered_uses_search_rows_on_the_base_table(self, memdb, fake_user):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=users)
        orders.append(orders, ''); set_cell(orders, 0, 0, 'Widget')
        orders.append(orders, ''); set_cell(orders, 1, 0, 'Gadget')

        filter_handler = fake_user.handlers[(orders, 'filter')]
        filter_handler(orders, False)
        search_handler = fake_user.handlers[(orders, 'search')]
        search_handler(orders, 'Widg')

        assert [row[0] for row in orders.rows] == ['Widget']

    def test_changed_selection_returns_warning_when_not_editing(self, memdb, fake_user):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=users)
        orders.editing = False
        users.value = 0
        orders.__link_table_selection_changed__(users, 0)
        filter_handler = fake_user.handlers[(orders, 'filter')]
        filter_handler(orders, False)

        changed_handler = fake_user.handlers[(orders, 'changed')]
        result = changed_handler(orders, 0)

        assert result.type == 'warning'
        assert result.value == 'The linked table is not in edit mode'


# ──────────────────────────────────────────────────────────────────────── #
#  Table -- persistent, linked (many-to-many)                              #
# ──────────────────────────────────────────────────────────────────────── #

class TestTableLinkedManyToMany:
    def test_link_holds_the_relation_fields_dict(self, memdb):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=[users, {'qty': int}])
        assert 'qty' in orders.link

    def test_regression_empty_payload_dict_still_creates_a_junction_not_an_fk(self, memdb):
        """Regression: many_to_one used to be computed as `not prop_types`,
        so link=[users, {}] -- many-to-many with no payload columns beyond
        src_id/tgt_id, documented in docs/persistent_tables.md §5.3 -- had
        an empty prop_types dict and silently collapsed into the
        many-to-one branch: Orders got a link_id FK column instead of an
        orders2users junction table. many_to_one must be decided by
        whether self.link is a list/tuple at all, not by whether the
        payload dict inside it happens to be empty."""
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=[users, {}])

        _link_table, _rel_field_names, rel_name = orders.rows.link
        assert rel_name is not None  # a real junction table name, not the m2o marker
        assert 'link_id' not in orders.rows.dbtable.table_fields

        existing_tables = {
            row[0] for row in
            Unishare.db._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert rel_name in existing_tables

    def test_headers_include_relation_field(self, memdb):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=[users, {'qty': int}])
        assert any(h.endswith('Qty') for h in orders.headers)

    def test_append_while_master_selected_creates_a_junction_link(self, memdb):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=[users, {'qty': int}])
        users.value = 0
        orders.__link_table_selection_changed__(users, 0)

        orders.append(orders, '')
        set_cell(orders, 0, 0, 'Widget')

        assert [row[0] for row in orders.rows] == ['Widget']  # visible under Alice's filter

    def test_regression_an_appended_row_has_the_cells_the_linked_rows_have(self, memdb):
        """src_id and tgt_id of the link came into it ahead of the fields of the link, and were shown in their columns."""
        users = make_users(memdb, ['Alice', 'Bob'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=[users, {'qty': int, 'note': str}])
        users.value = 1
        orders.__link_table_selection_changed__(users, 1)
        orders.append(orders, '')
        assert orders.append(orders, '') == [None, 2, None, None, 2]
        appended = [list(row) for row in orders.rows]
        orders.__link_table_selection_changed__(users, 1)
        assert appended == [list(row) for row in orders.rows]

    def test_a_field_of_the_link_is_stored_as_it_is_declared(self, memdb):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=[users, {'qty': int, 'code': str}])
        users.value = 0
        orders.__link_table_selection_changed__(users, 0)
        orders.append(orders, '')
        set_cell(orders, 0, 2, '007')
        set_cell(orders, 0, 3, '007')
        assert orders.rows[0] == [None, 1, 7, '007', 1]
        assert memdb.qlist('SELECT qty, code FROM Orders2Users') == [[7, '007']]

    def test_append_with_no_master_selected_creates_no_link(self, memdb):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=[users, {'qty': int}])
        orders.append(orders, '')
        set_cell(orders, 0, 0, 'Unlinked Widget')

        users.value = 0
        orders.__link_table_selection_changed__(users, 0)
        assert list(orders.rows) == []  # nothing linked to Alice

    def test_delete_removes_the_junction_row_not_the_order(self, memdb, fake_user):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=[users, {'qty': int}])
        users.value = 0
        orders.__link_table_selection_changed__(users, 0)
        orders.append(orders, '')

        orders.value = 0
        orders.delete(orders, 0)

        assert list(orders.rows) == []  # unlinked from Alice
        filter_handler = fake_user.handlers[(orders, 'filter')]
        filter_handler(orders, False)
        assert len(list(orders.rows)) == 1  # the order itself still exists

    def test_regression_selecting_a_child_row_links_it_via_real_ids_not_indices(self, memdb, fake_user):
        """Regression: changed_selection_causes__changing_links' m2m branch
        used to pass raw row-selection *indices* straight to
        add_links/delete_links, which build SQL directly from them and
        expect actual database ids. Selecting a child row to link it to the
        current master used to crash with a FOREIGN KEY constraint error
        (ids start at 1, indices at 0, so the "id" almost never exists)."""
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=[users, {'qty': int}])
        orders.editing = True

        orders.append(orders, '')  # unlinked order, created with nobody selected
        set_cell(orders, 0, 0, 'Widget')

        users.value = 0
        orders.__link_table_selection_changed__(users, 0)
        filter_handler = fake_user.handlers[(orders, 'filter')]
        filter_handler(orders, False)  # unfiltered: base list, select-to-link mode

        changed_handler = fake_user.handlers[(orders, 'changed')]
        orders.value = None
        changed_handler(orders, 0)  # select the Widget row -> should link, not crash with a FK error

        filter_handler(orders, True)  # back to filtered-by-Alice view
        assert [row[0] for row in orders.rows] == ['Widget']

    def test_regression_deselecting_a_child_row_unlinks_it_via_real_ids(self, memdb, fake_user):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=[users, {'qty': int}])
        orders.editing = True
        users.value = 0
        orders.__link_table_selection_changed__(users, 0)
        orders.append(orders, '')  # linked to Alice immediately

        filter_handler = fake_user.handlers[(orders, 'filter')]
        filter_handler(orders, False)
        changed_handler = fake_user.handlers[(orders, 'changed')]
        orders.value = 0
        changed_handler(orders, None)  # deselect -> unlink

        filter_handler(orders, True)
        assert list(orders.rows) == []

    def test_regression_filter_false_value_uses_position_not_raw_id(self, memdb, fake_user):
        """
        Many-to-many counterpart of TestTableLinkedManyToOne's version of
        this regression: the same self.value = [<raw db id>, ...] bug lived
        in the *shared* else branch of link_table_selection_changed, so
        calc_linked_rows (m2m) needed the same Dbtable.index_of_id fix as
        calc_linked_rows_fk (m2o). Forces an id/position gap via delete_row
        so the two numbers clearly diverge.
        """
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=[users, {'qty': int}])
        users.value = 0
        orders.__link_table_selection_changed__(users, 0)

        doomed = orders.append(orders, '')       # id=1, linked to Alice, deleted below
        alice_order = orders.append(orders, '')  # id=2, linked to Alice, ends up at position 0

        orders.rows.dbtable.delete_row(doomed[-1])  # cascades: also drops its junction row

        filter_handler = fake_user.handlers[(orders, 'filter')]
        filter_handler(orders, False)

        assert len(list(orders.rows)) == 1  # only alice_order is left at all
        assert orders.value == [0]           # position, not alice_order[-1] (== 2)

    def test_changed_selection_returns_warning_when_not_editing(self, memdb, fake_user):
        users = make_users(memdb, ['Alice'])
        orders = Table('Orders', id='Orders', fields={'item': str}, link=[users, {'qty': int}])
        orders.editing = False
        users.value = 0
        orders.__link_table_selection_changed__(users, 0)
        filter_handler = fake_user.handlers[(orders, 'filter')]
        filter_handler(orders, False)

        changed_handler = fake_user.handlers[(orders, 'changed')]
        result = changed_handler(orders, 0)

        assert result.type == 'warning'


# ──────────────────────────────────────────────────────────────────────── #
#  Seeding linked data at Table() construction time                        #
#  (the recipe documented in docs/persistent_tables.md, "Seeding linked    #
#  data at startup", and used by test_apps/db/screens/linked.py)           #
# ──────────────────────────────────────────────────────────────────────── #

class TestSeedingLinkedDataAtInit:
    """`link=(...)` only creates the junction table/FK column (see
    TestTableLinkedManyToOne/TestTableLinkedManyToMany above) - it never
    creates link *rows*. An app that wants ready-made relationships (like
    test_apps/db's "Linked tables" screen) has to call add_link/add_links
    itself, right after constructing both tables, guarded so the seeding
    only happens once even though a screen module's top level runs again
    for every new session.
    """

    def test_rows_kwarg_alone_creates_no_links(self, memdb):
        """This was the actual bug in test_apps/db/screens/linked.py:
        rows= seeds independent records on both sides of a link=(...)
        table, but creates zero relationships between them, so selecting
        any master row showed no linked children at all."""
        users = Table('Users', id='Users', fields={'name': str},
                       rows=[['Alice'], ['Bob']])
        orders = Table('Orders', id='Orders', fields={'item': str},
                        rows=[['Widget'], ['Gadget']],
                        link=(users, {'qty': int}))

        users.value = 0  # select Alice
        orders.__link_table_selection_changed__(users, 0)

        assert list(orders.rows) == []  # nobody has been linked to anybody

    def test_add_link_right_after_construction_makes_selection_show_linked_rows(self, memdb):
        """The fix: read back the raw (unfiltered) rows via dbtable, then
        add_link the pairs that should start out related. otable.rows
        itself can't be used for this - see the next test - because a
        many-to-many child table is already filtered to the (currently
        empty) selection view by the time Table() returns."""
        users = Table('Users', id='Users', fields={'name': str},
                       rows=[['Alice'], ['Bob']])
        orders = Table('Orders', id='Orders', fields={'item': str},
                        rows=[['Widget'], ['Gadget']],
                        link=(users, {'qty': int}))

        odbt = orders.rows.dbtable
        rel_name = orders.rows.link[2]
        alice_id = users.rows.dbtable.read_rows(limit=2)[0][-1]
        widget_id = odbt.read_rows(limit=2)[0][-1]
        odbt.add_link(widget_id, users.id, alice_id, link_index_name=rel_name,
                      link_fields={'qty': 3})

        users.value = 0  # select Alice
        orders.__link_table_selection_changed__(users, 0)

        assert [row[0] for row in orders.rows] == ['Widget']

    def test_a_many_to_many_child_table_starts_filtered_and_empty(self, memdb):
        """Documents why the seeding code (and the test above) reads rows
        via dbtable.read_rows() rather than the table's own .rows: for a
        many-to-many link, .rows is already the (empty, since no master is
        selected yet) filtered view by the time Table() returns, not the 2
        raw rows just inserted via rows=."""
        users = Table('Users', id='Users', fields={'name': str}, rows=[['Alice']])
        orders = Table('Orders', id='Orders', fields={'item': str},
                        rows=[['Widget'], ['Gadget']],
                        link=(users, {'qty': int}))

        assert list(orders.rows) == []
        assert orders.rows.dbtable.length == 2  # the rows exist - just not in .rows yet

    def test_seeding_guarded_by_existing_link_check_is_idempotent(self, memdb):
        """Mirrors screens/linked.py's `if not Unishare.db.qlist(...)`
        guard. A screen module's top level runs again for every new
        session, so building the tables and seeding their links must be
        safe to run more than once without duplicating links."""
        def build_and_seed():
            users = Table('Users', id='Users', fields={'name': str}, rows=[['Alice']])
            orders = Table('Orders', id='Orders', fields={'item': str},
                            rows=[['Widget']], link=(users, {'qty': int}))
            dbt = orders.rows.dbtable
            rel_name = orders.rows.link[2]
            if not Unishare.db.qlist(f'SELECT 1 FROM [{rel_name}] LIMIT 1'):
                alice_id = users.rows.dbtable.read_rows(limit=1)[0][-1]
                widget_id = dbt.read_rows(limit=1)[0][-1]
                dbt.add_link(widget_id, users.id, alice_id, link_index_name=rel_name,
                             link_fields={'qty': 3})
            return users, orders, rel_name

        build_and_seed()
        users, orders, rel_name = build_and_seed()  # simulates a second session loading the screen

        assert len(Unishare.db.qlist(f'SELECT * FROM [{rel_name}]')) == 1  # not duplicated

        users.value = 0
        orders.__link_table_selection_changed__(users, 0)
        assert [row[0] for row in orders.rows] == ['Widget']  # and the link still works


# ──────────────────────────────────────────────────────────────────────── #
#  Table.emit (LLM auto-fill)                                              #
# ──────────────────────────────────────────────────────────────────────── #

class TestTableEmit:
    @pytest.mark.asyncio
    async def test_noop_when_llm_off(self, llm_off, fake_get_property):
        t = Table('t', headers=['Name', 'Age'], rows=[['Alice', None]], value=0, llm=True)
        t._llm_dependencies = {'Age': True}
        result = await t.emit()
        assert result is None
        assert fake_get_property.calls == []

    @pytest.mark.asyncio
    async def test_noop_when_llm_attribute_not_set(self, llm_on, fake_get_property):
        t = Table('t', headers=['Name', 'Age'], rows=[['Alice', None]], value=0)
        result = await t.emit()
        assert result is None
        assert fake_get_property.calls == []

    @pytest.mark.asyncio
    async def test_fills_missing_field_for_selected_row_using_deps_true(self, llm_on, fake_get_property):
        fake_get_property.result = 42
        t = Table('t', headers=['Name', 'Age'], rows=[['Alice', None]], value=0, llm=False)
        t._llm_dependencies = {'Age': True}  # True -> whole row as context
        result = await t.emit()
        assert result is t
        assert plain(t.rows)[0][1] == 42

    @pytest.mark.asyncio
    async def test_does_not_touch_a_field_that_already_has_a_value(self, llm_on, fake_get_property):
        t = Table('t', headers=['Name', 'Age'], rows=[['Alice', 30]], value=0, llm=False)
        t._llm_dependencies = {'Age': True}
        await t.emit()
        assert fake_get_property.calls == []
        assert plain(t.rows)[0][1] == 30

    @pytest.mark.asyncio
    async def test_only_processes_selected_rows(self, llm_on, fake_get_property):
        fake_get_property.result = 99
        t = Table('t', headers=['Name', 'Age'],
                  rows=[['Alice', None], ['Bob', None]], value=0, llm=False)
        t._llm_dependencies = {'Age': True}
        await t.emit()
        rows = plain(t.rows)
        assert rows[0][1] == 99
        assert rows[1][1] is None  # Bob wasn't selected, left untouched

    @pytest.mark.asyncio
    async def test_explicit_dependency_list_builds_context_from_named_fields(self, llm_on, fake_get_property):
        t = Table('t', headers=['Name', 'Country', 'Capital'],
                  rows=[['Alice', 'France', None]], value=0, llm=False)
        t._llm_dependencies = {'Capital': ['Country']}
        await t.emit()
        name, context, type_, options = fake_get_property.calls[0]
        assert name == 'Capital'
        assert 'France' in context

    @pytest.mark.asyncio
    async def test_exact_mode_skips_field_with_an_unfilled_explicit_dependency(self, llm_on, fake_get_property):
        t = Table('t', headers=['Name', 'Country', 'Capital'],
                  rows=[['Alice', None, None]], value=0, llm=True)  # exact mode
        t._llm_dependencies = {'Capital': ['Country']}  # Country isn't filled in
        result = await t.emit()
        assert result is None
        assert fake_get_property.calls == []

    @pytest.mark.asyncio
    async def test_regression_dependency_as_unit_uses_its_name_and_value(self, llm_on, fake_get_property):
        """Regression: `value = values.get(dep, None)` used to run before
        dep's type was even inspected. `values` is keyed by this table's
        own column headers, so for a Unit-typed dep (an external widget,
        not a column of this table) that lookup was always None -- the
        isinstance(dep, Unit) branch that reads dep.value directly was
        dead code, so a Unit dependency's actual value was never used."""
        dep_unit = Unit('Country', value='France')
        t = Table('t', headers=['Name', 'Capital'], rows=[['Alice', None]], value=0, llm=False)
        t._llm_dependencies = {'Capital': [dep_unit]}
        await t.emit()
        name, context, type_, options = fake_get_property.calls[0]
        assert 'Country' in context and 'France' in context

    @pytest.mark.asyncio
    async def test_regression_invalid_dependency_type_always_raises(self, llm_on, fake_get_property):
        """Regression: for the same reason as above, an invalid (neither
        str nor Unit) dependency only ever raised if `values.get(dep)`
        happened to find a match -- for a genuinely invalid dep (e.g. an
        int) that's never the case, so the "raise AttributeError" meant to
        guard against exactly this was itself unreachable and the bad
        dependency was silently skipped instead."""
        t = Table('t', headers=['Name', 'Capital'], rows=[['Alice', None]], value=0, llm=False)
        t._llm_dependencies = {'Capital': [123]}  # neither a str nor a Unit
        with pytest.raises(AttributeError):
            await t.emit()

