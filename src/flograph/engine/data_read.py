"""When the data behind a report was read, and how old its newest file is.

A report is read far from flograph and often much later, and a figure on it
looks the same whether it was worked out this morning or last week. So the
page says it: "Data read on 26 December 2026 at 07:02."

The time comes from the record each step keeps of what it read
(`flograph.sources`), and from the time of its result where there is no such
record: a database leaves none. Above all the line must never be newer than
the figures it stands under. A table frozen yesterday shows yesterday's rows
although its CSV has been read again since, so nothing above a result counts
as read later than that result was made.

What was typed into the flow was not read. Neither is a picture, nor what a
control was set to. Qt-free.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable, Mapping, Optional

from flograph import sources
from flograph.core.ports import is_flow
from flograph.core.reportlinks import card_text, embedded_nodes

from . import asking

_SHELL_COMMAND = "flograph.automation.shell_command"

#: Asks the web whatever is wired into it, which is only part of the question.
_HTTP_REQUEST = "flograph.connect.http_request"

#: The files these name are how something looks, a logo or an icon.
_LOOKS = ("flograph.viz.", "flograph.io.write_icon")


@dataclass(frozen=True)
class DataRead:
    """When it was read, as clock times. All None if nothing was."""
    first: Optional[float] = None
    last: Optional[float] = None
    #: when the newest file was saved, if that was not the day it was read on:
    #: a feed that has stopped is read every morning all the same
    newest_file: Optional[float] = None

    def in_words(self) -> str:
        """To go in a sentence of somebody's own: "26 December 2026 at
        07:02". "" if nothing was read."""
        if self.first is None:
            return ""
        words = _moment(self.first)
        if self._days():
            words += f" to {_moment(self.last)}"
        if self.newest_file is not None:
            words += f" (newest file saved {_day(self.newest_file)})"
        return words

    def sentence(self) -> str:
        """The line a report ends with."""
        if self.first is None:
            return ""
        words = (f"Data read between {_moment(self.first)} and "
                 f"{_moment(self.last)}." if self._days() else
                 f"Data read on {_moment(self.first)}.")
        if self.newest_file is not None:
            words += f" Newest file saved {_day(self.newest_file)}."
        return words

    def _days(self) -> bool:
        return _day(self.first) != _day(self.last)


def _day(stamp: float) -> str:
    when = datetime.fromtimestamp(stamp)
    return f"{when.day} {when:%B %Y}"


def _moment(stamp: float) -> str:
    return f"{_day(stamp)} at {datetime.fromtimestamp(stamp):%H:%M}"


def on_page(graph, cache, body: str, card=None) -> DataRead:
    """Of everything a report page with this text shows, or a report `card`
    whose text it is."""
    if cache is None:
        return DataRead()
    # not a card on the page: that is its text, and what it shows is here too
    return behind(graph, cache, [
        nid for nid in embedded_nodes(graph, body, card)
        if card_text(graph.nodes[nid]) is None])


def behind(graph, cache, node_ids: Iterable[str]) -> DataRead:
    """Of the results these steps have. A step without one shows nothing, so
    it says nothing."""
    return behind_saved(graph, cache.reads, made_at(graph, cache), node_ids)


def made_at(graph, cache) -> dict[str, float]:
    """`{node id: when its result was made}`."""
    entries = {nid: cache.get(nid) for nid in graph.nodes}
    return {nid: entry.timestamp for nid, entry in entries.items() if entry}


def behind_saved(graph, reads: Mapping[str, dict], made: Mapping[str, float],
                 node_ids: Iterable[str]) -> DataRead:
    """`behind`, for results that are still in a project's file."""
    # {step: (the oldest, the newest)} of the results shown that its own went
    # into. No part of a result was read later than it was made.
    until = {nid: (math.inf, math.inf) for nid in node_ids if nid in made}
    times: list[float] = []
    saved: list[tuple[Optional[float], float]] = []
    for nid in reversed(graph.topo_order()) if until else ():
        if nid not in until:
            continue
        oldest, newest = until[nid]
        own = made.get(nid, math.inf)
        for source in _wired_to(graph, nid):
            low, high = until.get(source, (math.inf, -math.inf))
            until[source] = min(low, oldest, own), max(high, min(newest, own))
        at = read_at(graph, nid, reads, made)
        if at is not None and min(at, newest) < math.inf:
            times += [min(at, oldest), min(at, newest)]
            saved += [(when, min(at, newest))
                      for when in sources.saved_at(reads.get(nid))]
    if not times:
        return DataRead()
    return DataRead(min(times), max(times), _newest_file(saved))


def last_reads(graph, cache) -> dict[str, float]:
    """`{step: behind(graph, cache, [step]).last}` for every step that has
    one, in one go through the flow: to ask for one after the other takes the
    whole flow each time."""
    reads, made = cache.reads, made_at(graph, cache)
    found: dict[str, float] = {}
    # the same for the steps below: `inf` as in `read_at`
    below: dict[str, float] = {}
    for nid in graph.topo_order():
        times = [min(below[source], made.get(nid, math.inf))
                 for source in _wired_to(graph, nid) if source in below]
        at = read_at(graph, nid, reads, made)
        if at is not None:
            times.append(at)
        if times:
            below[nid] = max(times)
        known = [when for when in times if when < math.inf]
        if known and nid in made:
            found[nid] = max(known)
    return found


def _newest_file(saved: list[tuple[Optional[float], float]]
                 ) -> Optional[float]:
    """Of `(when a file was saved, when it was read)`: see
    `DataRead.newest_file`. None as well if one of them can't be told, which
    may be the newest: a folder read by an older flograph, or a file that has
    been replaced since what is shown was made from it."""
    if not saved or any(when is None or when > read for when, read in saved):
        return None
    when, read = max(saved)
    return when if _day(when) != _day(read) else None


def _wired_to(graph, node_id: str) -> set[str]:
    """The steps this one has a value from. Not one it only runs after."""
    return {wire.src_node for wire in graph.in_connections(node_id)
            if not is_flow(wire.dst_port)}


def read_at(graph, node_id: str, reads: Mapping[str, dict],
            made: Mapping[str, float]) -> Optional[float]:
    """When this step last read something from outside the flow: None if it
    doesn't, `inf` if only the steps below it can tell. The result of one with
    Drop Output on may be gone. And a control says when it was last set; the
    file it names is opened by the step that is given its name."""
    node, record = graph.nodes[node_id], reads.get(node_id)
    own_code = sources.own_code(node) or node.type_id == _SHELL_COMMAND
    if node.bypassed or (not own_code and node.type_id.startswith(_LOOKS)):
        return None
    if not (sources.files(record) or _asks_outside(graph, node, own_code)
            or (record is None and sources.planned(node, node.params, {}))):
        return None
    if _is_control(node):
        return math.inf
    return min(sources.read_when(record), made.get(node_id, math.inf))


def asks_again(graph, reads: Mapping[str, dict], node_ids: Iterable[str],
               flags, children: "Optional[Mapping[str, asking.Inside]]" = None
               ) -> list[str]:
    """Of these steps, those that a Refresh has to run to hear of anything
    new: they read a database or the web, and left no file to look at. `flags`
    are the engine's own (engine.scheduler.RunFlags).

    A flow that one of them runs is looked into on its disk. The window's
    thread gives `children` instead, what `asking.look_into` found of
    `asking.child_flows`. A flow that isn't there says nothing."""
    ids = [nid for nid in node_ids
           if not asking.is_held(graph.nodes[nid], flags)]
    if children is None:
        children = asking.look_into(asking.child_flows(graph, ids, flags),
                                    graph.place)
    settings = asking.settings_of(graph)

    def is_asked(node) -> bool:
        params = settings(node)
        return asking.is_to_be_asked(
            node, params, reads.get(node.id),
            children.get(asking.child_flow(node, params)))

    return [nid for nid in ids if is_asked(graph.nodes[nid])]


def _asks_outside(graph, node, own_code: bool) -> bool:
    """Whether this step reads something that leaves no file to go by: a
    database, a web address, or anything at all."""
    if sources.runs_every_time(node):
        return True
    if (_is_control(node) or (_is_wired(graph, node.id)
                              and node.type_id != _HTTP_REQUEST)):
        return False
    return own_code or (node.spec.category in ("IO", "Connect")
                        and not sources.reads_nothing(node.spec))


def _is_control(node) -> bool:
    return (node.type_id.startswith("flograph.input.")
            or node.spec.card in ("control", "form"))


def _is_wired(graph, node_id: str) -> bool:
    """Not by a `${name}`, which is only a setting."""
    return any(wire.dst_port and not is_flow(wire.dst_port)
               for wire in graph.in_connections(node_id))
