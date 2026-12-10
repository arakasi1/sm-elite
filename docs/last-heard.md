# Last heard

Last heard lists who keyed up, where, and for how long. It needs `[history] enabled = yes` (the default); entries are kept for `keep_days` (default 30). Each browser picks how many rows it shows under **Settings**, then **Display**.

## One row per transmission

Every node SM-Elite watches records its own key-ups: its local receiver keying, and each link whose audio comes in. On a linked network the same audio is heard on several of them. One RF key-up on a repeater is recorded on the repeater (its receiver), on the hub (the link from that repeater), and on every other repeater in the hub (the link from the hub).

Last heard groups those records into one row per **transmission**, shown at its **origin**:

- A key-up whose audio came over a link from another node SM-Elite watches is an **echo**. It is stored, but not shown as a row of its own.
- An echo with no record on the node it came from around that time is shown as its own row after all, as it was before this grouping. That happens when SM-Elite can't read that node (it is down, or its AMI login fails), so a site with an unreadable node loses no rows, and when that node sent audio it didn't hear itself, such as an ID or announcement played on a hub (one row on each node that heard it). A live echo waits a second for its origin to show before it is listed.
- Everything else is an origin: a node's own receiver, or a link from a node SM-Elite does not watch (an outside node, an app user, a reflector).
- A page that shows only some nodes lists every transmission heard on any of them, so a page showing just the hub still lists a repeater's RF key-ups.

The grouping happens when Last heard is read; the stored records stay one per node and source ([ADR 0001](adr/0001-last-heard-merges-on-display-only.md)). With nodes that aren't linked to each other, every record is its own origin, so Last heard looks as it always has.

With [node roles](configuration.md#node-roles-labels-and-operators) set, the rows read by origin and hub: "**Ridge Hill** RF · in Hub", or an outside talker with the hub they talked on ("1981 · N0OUT Home station · Hub"). The hub is read from which hubs heard the origin directly, so older rows keep the hub they were in at the time.

Talkers behind a node SM-Elite doesn't watch still show as that node: AllStar reports only the direct link audio came in on.

## Kerchunks

Every key-up is kept, however short. A key-up on a node's own receiver shorter than `kerchunk_seconds` (default 1.5 s) is a **kerchunk**: it is tagged "kerchunk" in the list. With [node roles](configuration.md#node-roles-labels-and-operators) set, only nodes with `role = repeater` have kerchunks; without roles, any node's receiver does. Short link key-ups are not tagged. To hide kerchunks in one browser, tick **Hide kerchunks** under **Settings**, then **Display**.

| `[history]` key | Default | Meaning |
| --- | --- | --- |
| `kerchunk_seconds` | `1.5` | Local-receiver key-ups shorter than this are tagged as kerchunks |

## Polling

The local receiver has no timer in AllStar, so SM-Elite only sees it keyed at a poll. Nodes with `role = repeater` are polled every 0.4 s, the fastest SM-Elite polls, whatever their `pollinterval`. SM-Elite polls all its nodes in one cycle that runs as often as its fastest node needs, so while a repeater is polled, every node is polled every 0.4 s. Sites without repeaters keep their `pollinterval` (0.4 s at the fastest, 1 s by default).

## API

`GET /api/heard?nodes=1990,1993&limit=50` returns `{"enabled", "items", "live"}`. Each item is one transmission: the origin record's `id`, `node`, `source`, `desc`, `kind` (`local` or `link`), `started`, `ended`, `seconds` and `live`, plus `kerchunk`, `heard_on` (every watched node that heard it, origin first) and `hubs` (the hubs that heard it directly). `limit` counts transmissions. Add `kerchunks=no` to leave kerchunks out. One request reads a bounded number of stored records, so on a log that is nearly all kerchunks, `kerchunks=no` can return fewer than `limit`.
