import math
import typer
from rich.console import Console

from faff_core import Workspace

app = typer.Typer(help="Show a visual timeline of the day's sessions.")

MAX_HEIGHT = 5  # max connector/gap lines between events


@app.callback(invoke_without_command=True)
def timeline(
    ctx: typer.Context,
    date: str = typer.Argument(None),
):
    """
    Show a visual timeline of the day's sessions.

    Concurrent sessions are shown in parallel columns. Session and gap heights
    are scaled proportionally (sqrt) so longer durations appear taller.

    Examples:
        faff timeline
        faff timeline yesterday
        faff timeline 2026-03-30
    """
    ws: Workspace = ctx.obj
    console = Console()
    resolved_date = ws.parse_natural_date(date)
    log = ws.logs.get_log(resolved_date)
    now = ws.now()

    sessions = sorted(log.timeline, key=lambda s: s.start)

    if not sessions:
        console.print("[dim]No sessions recorded.[/dim]")
        return

    # --- Lane assignment ---
    lane_ends = []
    lane_assignments = {}  # session.id -> lane index

    for s in sessions:
        s_end = s.end or now
        lane = next((i for i, e in enumerate(lane_ends) if e <= s.start), len(lane_ends))
        if lane == len(lane_ends):
            lane_ends.append(s_end)
        else:
            lane_ends[lane] = s_end
        lane_assignments[s.id] = lane

    num_lanes = len(lane_ends)

    # --- Session colours ---
    palette = ['green', 'cyan', 'magenta', 'yellow', 'blue']
    session_colors = {s.id: palette[i % len(palette)] for i, s in enumerate(sessions)}

    # --- Build event list ---
    # 'active' events represent still-running sessions pinned to now.
    # Sort order at equal times: ends first, then actives, then starts.
    events = []
    for s in sessions:
        events.append((s.start, 'start', s))
        if s.end:
            events.append((s.end, 'end', s))
        else:
            events.append((now, 'active', s))

    def event_sort_key(e):
        time, type_, session = e
        # Zero-duration sessions (end == start): sort start before end so the
        # session is in active_ids when its end event fires.
        # All other cases: ends before starts so handoffs remove the outgoing
        # session before adding the incoming one.
        is_zero_dur = type_ in ('start', 'end') and session.end and session.end == session.start
        if is_zero_dur:
            return (time, {'start': 0, 'end': 1}[type_])
        return (time, {'end': 0, 'active': 1, 'start': 2}[type_])

    events.sort(key=event_sort_key)

    # --- Helpers ---
    def fmt_dur(total_seconds):
        minutes = int(total_seconds // 60)
        h, m = divmod(minutes, 60)
        if h and m:
            return f"{h}h {m}m"
        if h:
            return f"{h}h"
        return f"{m}m"

    def lane_color(lane_idx, active_sids):
        for sid in active_sids:
            if lane_assignments.get(sid) == lane_idx:
                return session_colors.get(sid)
        return None

    def make_lane_str(active, event_lane=None, event_char=None):
        parts = []
        for i in range(num_lanes):
            if i == event_lane:
                parts.append(event_char)
            elif any(lane_assignments[sid] == i for sid in active):
                c = lane_color(i, active)
                parts.append(f'[{c}]│[/{c}]' if c else '│')
            else:
                parts.append(' ')
        return ''.join(parts)

    # --- Build render plan (two-pass for sqrt scaling) ---
    # Pass 1: collect all inter-event segments with type and duration
    plan = []
    active_ids = set()
    last_time = None

    for event_time, event_type, session in events:
        sid = session.id

        if last_time is not None and event_time != last_time:
            seg_secs = (event_time - last_time).total_seconds()
            if seg_secs >= 60:  # suppress sub-minute segments (e.g. now vs session end)
                if active_ids:
                    plan.append(('connector', seg_secs, frozenset(active_ids)))
                else:
                    plan.append(('gap', seg_secs, None))

        plan.append(('event', event_time, event_type, session))

        if event_type == 'start':
            active_ids.add(sid)
        elif event_type == 'end':
            active_ids.discard(sid)

        last_time = event_time

    # Pass 2: find max segment duration for sqrt scaling
    seg_durations = [item[1] for item in plan if item[0] in ('connector', 'gap')]
    max_secs = max(seg_durations) if seg_durations else 1.0

    def scaled_height(secs):
        return max(1, round(math.sqrt(secs / max_secs) * MAX_HEIGHT))

    # Pre-process: annotate end events that lead into a gap with the gap duration,
    # and mark those gap items as consumed so they aren't rendered separately.
    consumed = set()
    for i, item in enumerate(plan):
        if item[0] == 'event' and item[2] == 'end':
            j = i + 1
            # Skip past connectors and simultaneous end events at the same time
            while j < len(plan) and (
                plan[j][0] == 'connector' or
                (plan[j][0] == 'event' and plan[j][2] == 'end' and plan[j][1] == item[1])
            ):
                j += 1
            if j < len(plan) and plan[j][0] == 'gap':
                plan[i] = item + (plan[j][1],)  # append break_secs
                consumed.add(j)

    # Pass 3: render
    active_ids = set()
    prev_shown_time = None
    sep = " [dim]·[/dim] "

    for idx, item in enumerate(plan):
        if idx in consumed:
            if item[0] == 'gap':
                # Gap label moved to the preceding ● line; still render ┊ height lines
                _, gap_secs, _ = item
                height = scaled_height(gap_secs)
                for _ in range(height):
                    console.print(f"       [dim]┊[/dim]")
            # active/start events consumed by lookahead: skip entirely
            continue

        if item[0] == 'connector':
            _, seg_secs, frozen_active = item
            height = scaled_height(seg_secs)
            lane_str = make_lane_str(frozen_active)
            for _ in range(height):
                console.print(f"       {lane_str}")

        elif item[0] == 'gap':
            _, gap_secs, _ = item
            height = scaled_height(gap_secs)
            for _ in range(height):
                console.print(f"       [dim]┊[/dim]")

        else:  # event
            _, event_time, event_type, session = item[:4]
            sid = session.id
            color = session_colors[sid]
            time_fmt = event_time.strftime('%H:%M')
            time_str = time_fmt if time_fmt != prev_shown_time else '     '

            if event_type == 'start':
                # Collect all simultaneous start events
                starts_now = [session]
                j = idx + 1
                while j < len(plan) and plan[j][0] == 'event' and plan[j][2] == 'start' and plan[j][1] == event_time:
                    starts_now.append(plan[j][3])
                    consumed.add(j)
                    j += 1
                # Build lane string with ● for each starting lane
                parts = []
                for i in range(num_lanes):
                    s_in_lane = next((s for s in starts_now if lane_assignments.get(s.id) == i), None)
                    if s_in_lane:
                        c = session_colors[s_in_lane.id]
                        parts.append(f'[{c}]●[/{c}]')
                    elif any(lane_assignments[s2] == i for s2 in active_ids):
                        c = lane_color(i, active_ids)
                        parts.append(f'[{c}]│[/{c}]' if c else '│')
                    else:
                        parts.append(' ')
                lane_str = ''.join(parts)
                for s in starts_now:
                    active_ids.add(s.id)
                # First label inline with the dots; subsequent labels on connector lines below
                for i, s in enumerate(starts_now):
                    c = session_colors[s.id]
                    if s.end:
                        elapsed = (s.end - s.start).total_seconds()
                        dur_str = f"[white]{fmt_dur(elapsed)}[/white]"
                    else:
                        elapsed = (now - s.start).total_seconds()
                        dur_str = f"[white]{fmt_dur(elapsed)}…[/white]"
                    label = f"[{c}]{s.title or '(untitled)'}[/{c}]{sep}{dur_str}{sep}[dim]{s.id[:8]}[/dim]"
                    if i == 0:
                        console.print(f" {time_str} {lane_str} {label}")
                    else:
                        connector = make_lane_str(active_ids)
                        console.print(f"       {connector} {label}")
                prev_shown_time = time_fmt

            elif event_type == 'end':
                # Collect all simultaneous end events
                ends_now = [session]
                j = idx + 1
                while j < len(plan) and plan[j][0] == 'event' and plan[j][2] == 'end' and plan[j][1] == event_time:
                    ends_now.append(plan[j][3])
                    consumed.add(j)
                    j += 1
                # Build lane string with ● for each ending lane
                parts = []
                for i in range(num_lanes):
                    s_in_lane = next((s for s in ends_now if lane_assignments.get(s.id) == i), None)
                    if s_in_lane:
                        c = session_colors[s_in_lane.id]
                        parts.append(f'[{c}]●[/{c}]')
                    elif any(lane_assignments[s2] == i for s2 in active_ids if s2 not in {s.id for s in ends_now}):
                        c = lane_color(i, active_ids)
                        parts.append(f'[{c}]│[/{c}]' if c else '│')
                    else:
                        parts.append(' ')
                lane_str = ''.join(parts)
                for s in ends_now:
                    active_ids.discard(s.id)
                if active_ids:
                    console.print(f" {time_str} {lane_str}")
                else:
                    break_secs = item[4] if len(item) > 4 else None
                    # Build a full-width lane string: colored ● for ending lanes,
                    # plain white ● at lane 0 if nothing ends there (anchors ┊ alignment).
                    be_parts = []
                    for i in range(num_lanes):
                        s_in_ends = next((s for s in ends_now if lane_assignments.get(s.id) == i), None)
                        if s_in_ends:
                            c = session_colors[s_in_ends.id]
                            be_parts.append(f'[{c}]●[/{c}]')
                        elif i == 0:
                            be_parts.append('●')
                        else:
                            be_parts.append(' ')
                    be_lane_str = ''.join(be_parts)
                    if break_secs is not None:
                        console.print(f" {time_str} {be_lane_str} [white]Break[/white]{sep}[white]{fmt_dur(break_secs)}[/white]")
                    else:
                        # Check for sequential handoff (start at same time)
                        next_starts = []
                        k = idx + 1
                        while k < len(plan) and plan[k][0] == 'event' and plan[k][2] == 'start' and plan[k][1] == event_time:
                            next_starts.append(plan[k][3])
                            consumed.add(k)
                            k += 1
                        if next_starts:
                            for s in next_starts:
                                active_ids.add(s.id)
                            for i, s in enumerate(next_starts):
                                c = session_colors[s.id]
                                if s.end:
                                    elapsed = (s.end - s.start).total_seconds()
                                    dur_str = f"[white]{fmt_dur(elapsed)}[/white]"
                                else:
                                    elapsed = (now - s.start).total_seconds()
                                    dur_str = f"[white]{fmt_dur(elapsed)}…[/white]"
                                label = f"[{c}]{s.title or '(untitled)'}[/{c}]{sep}{dur_str}{sep}[dim]{s.id[:8]}[/dim]"
                                parts = []
                                for li in range(num_lanes):
                                    s_in_ends = next((e for e in ends_now if lane_assignments.get(e.id) == li), None)
                                    s_in_starts = next((st for st in next_starts if lane_assignments.get(st.id) == li), None)
                                    if s_in_starts:
                                        lc = session_colors[s_in_starts.id]
                                        parts.append(f'[{lc}]●[/{lc}]')
                                    elif s_in_ends:
                                        lc = session_colors[s_in_ends.id]
                                        parts.append(f'[{lc}]●[/{lc}]')
                                    elif any(lane_assignments[s2] == li for s2 in active_ids if s2 not in {s.id for s in next_starts}):
                                        lc = lane_color(li, active_ids)
                                        parts.append(f'[{lc}]│[/{lc}]' if lc else '│')
                                    else:
                                        parts.append(' ')
                                merged_lane = ''.join(parts)
                                if i == 0:
                                    console.print(f" {time_str} {merged_lane} {label}")
                                else:
                                    connector = make_lane_str(active_ids)
                                    console.print(f"       {connector} {label}")
                        else:
                            console.print(f" {time_str} {be_lane_str} [white]End[/white]")
                prev_shown_time = time_fmt

            else:  # active — collect all simultaneous active events and render on one line
                active_now = [session]
                j = idx + 1
                while j < len(plan) and plan[j][0] == 'event' and plan[j][2] == 'active' and plan[j][1] == event_time:
                    active_now.append(plan[j][3])
                    consumed.add(j)
                    j += 1
                parts = []
                for i in range(num_lanes):
                    s_in_lane = next((s for s in active_now if lane_assignments.get(s.id) == i), None)
                    if s_in_lane:
                        c = session_colors[s_in_lane.id]
                        parts.append(f'[{c}]○[/{c}]')
                    elif any(lane_assignments[s2] == i for s2 in active_ids if s2 not in {s.id for s in active_now}):
                        c = lane_color(i, active_ids)
                        parts.append(f'[{c}]│[/{c}]' if c else '│')
                    else:
                        parts.append(' ')
                lane_str = ''.join(parts)
                for s in active_now:
                    active_ids.discard(s.id)
                console.print(f" {time_str} {lane_str} [dim]Now[/dim]")
                prev_shown_time = time_fmt

    # Summary line
    summary = log.summary(now)
    total_secs = sum(((s.end or now) - s.start).total_seconds() for s in sessions)
    total = fmt_dur(total_secs)

    # Elapsed = union of session intervals (excludes breaks, overlaps counted once)
    merged = []
    for s in sorted(sessions, key=lambda s: s.start):
        s_end = s.end or now
        if merged and s.start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], s_end))
        else:
            merged.append((s.start, s_end))
    elapsed_secs = sum((e - s).total_seconds() for s, e in merged)
    wallclock = fmt_dur(elapsed_secs)
    console.print()
    if summary['has_concurrent_sessions']:
        console.print(f"  [dim]{total} tracked{sep}{wallclock} elapsed (concurrent sessions)[/dim]")
    else:
        console.print(f"  [dim]{total} tracked{sep}{wallclock} elapsed[/dim]")
