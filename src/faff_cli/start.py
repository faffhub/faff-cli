import typer
from collections import defaultdict
from types import SimpleNamespace

from titlecase import titlecase

from faff_cli.ui import FuzzyItem, fuzzy_select
from faff_cli.config import load_config

from faff_core import Workspace

app = typer.Typer(help="Start a new task or activity.")


def prettify_path_label(path: str) -> str:
    namespace = path.split(":")[0]
    path = path[len(namespace) + 1:] if namespace else path
    parts = path.strip("/").split("/")
    if not parts:
        return ""

    *prefix, raw_name = parts
    name = raw_name.replace("-", " ")
    name = titlecase(name)
    context = "/".join(prefix)

    return f"{name} ({namespace}:{path})" if context else name


def nicer(strings) -> list[FuzzyItem]:
    return [
        FuzzyItem(name=prettify_path_label(s), value=s, decoration=s)
        for s in strings
    ]


def _filter_sessions(all_sessions, title, context=None):
    """Filter sessions by title, then by context fields, falling back to title-only if nothing matches."""
    title_matching = [s for s in all_sessions if getattr(s, 'title', None) == title]
    if not context:
        return title_matching
    matching = [
        s for s in title_matching
        if all(getattr(s, k, None) == v for k, v in context.items() if v is not None)
    ]
    return matching if matching else title_matching


def get_title_choices(all_sessions):
    """Build title choices from historical sessions, sorted by frequency.

    Hint sessions (synthetic, from plans) are shown with a '→' marker.
    Historical sessions are shown with a count like (3).
    """
    title_counts = defaultdict(int)
    title_is_hint = {}
    for session in all_sessions:
        title = getattr(session, 'title', None)
        if not title:
            continue
        if getattr(session, '_is_hint', False):
            title_is_hint.setdefault(title, True)
        else:
            title_counts[title] += 1
            title_is_hint[title] = False

    # Separate historical (count > 0) from hints-only
    historical = [(t, c) for t, c in title_counts.items() if c > 0]
    historical.sort(key=lambda x: x[1], reverse=True)
    hints_only = [t for t, is_hint in title_is_hint.items() if is_hint and t not in title_counts]

    choices = []
    for title, count in historical:
        choices.append(FuzzyItem(name=title, value=title, decoration=f"({count})"))
    for title in hints_only:
        choices.append(FuzzyItem(name=title, value=title, decoration="↑"))

    return choices


def get_weighted_field_choices(field_name, alias, all_sessions, all_values, context=None):
    """Build weighted FuzzyItem list for a field, conditioned on alias and any previously chosen fields.

    Real historical sessions drive frequency counts and decoration.
    Hint sessions (synthetic) contribute ordering only — they appear with '→' if not in history.
    """
    matching = _filter_sessions(all_sessions, alias, context)

    # Count only real sessions for frequency display
    field_freq = defaultdict(int)
    hint_only_vals = set()
    for session in matching:
        val = getattr(session, field_name, None)
        if not val:
            continue
        if getattr(session, '_is_hint', False):
            hint_only_vals.add(val)
        else:
            field_freq[val] += 1

    # Values in hint_only_vals that also appear in real history are not hint-only
    hint_only_vals -= set(field_freq.keys())

    correlated = sorted(field_freq.items(), key=lambda x: x[1], reverse=True)
    correlated_set = {v for v, _ in correlated}

    all_historical = {getattr(s, field_name, None) for s in all_sessions if not getattr(s, '_is_hint', False)}
    all_historical.discard(None)
    all_known = dict.fromkeys(list(all_values) + sorted(all_historical))
    others = [v for v in all_known if v not in correlated_set and v not in hint_only_vals]

    choices = []
    for val, count in correlated:
        name = prettify_path_label(val)
        if not name:
            continue
        decoration = f"{val} ({count})"
        choices.append(FuzzyItem(name=name, value=val, decoration=decoration))

    for val in hint_only_vals:
        name = prettify_path_label(val)
        if not name:
            continue
        choices.append(FuzzyItem(name=name, value=val, decoration=f"{val} ↑"))

    for val in others:
        name = prettify_path_label(val)
        if not name:
            continue
        choices.append(FuzzyItem(name=name, value=val, decoration=val))

    return choices


def get_weighted_tracker_choices(alias, all_sessions, all_tracker_ids, tracker_names, context=None, chosen_trackers=None):
    """Build weighted tracker choices conditioned on alias and previously chosen fields.

    Returns (choices, has_correlated) where has_correlated indicates whether any
    trackers were historically associated with this context.
    """
    matching = _filter_sessions(all_sessions, alias, context)

    tracker_freq = defaultdict(int)
    for session in matching:
        for tracker in (getattr(session, 'trackers', None) or []):
            tracker_freq[tracker] += 1

    chosen_set = set(chosen_trackers or [])
    remaining = [t for t in all_tracker_ids if t not in chosen_set]

    correlated = sorted(
        [(t, tracker_freq[t]) for t in remaining if t in tracker_freq],
        key=lambda x: x[1], reverse=True
    )
    correlated_set = {t for t, _ in correlated}
    others = [t for t in remaining if t not in correlated_set]

    choices = []
    for tracker_id, count in correlated:
        name = tracker_names.get(tracker_id, tracker_id)
        decoration = f"{tracker_id} ({count})" if count > 0 else tracker_id
        choices.append(FuzzyItem(name=name, value=tracker_id, decoration=decoration))
    for tracker_id in others:
        name = tracker_names.get(tracker_id, tracker_id)
        choices.append(FuzzyItem(name=name, value=tracker_id, decoration=tracker_id))

    return choices, bool(correlated)


def _hints_to_sessions(hints):
    """Convert hint dicts to session-like objects for the heuristic weighting pool."""
    return [
        SimpleNamespace(
            title=h["title"],
            role=h.get("role"),
            subject=h.get("subject"),
            impact=h.get("impact"),
            mode=h.get("mode"),
            trackers=h.get("trackers") or [],
            _is_hint=True,
        )
        for h in hints
    ]


def _resolve_tracker(hints, role, subject, impact, mode, exclude=None):
    """Find hints whose field constraints all match the given session values."""
    exclude = set(exclude or [])
    matches = []
    for h in hints:
        tracker_ids = h.get("trackers") or []
        if not tracker_ids:
            continue
        if all(tid in exclude for tid in tracker_ids):
            continue
        if (h.get("role") is None or h["role"] == role) and \
           (h.get("subject") is None or h["subject"] == subject) and \
           (h.get("impact") is None or h["impact"] == impact) and \
           (h.get("mode") is None or h["mode"] == mode):
            if any(h.get(f) is not None for f in ("role", "subject", "impact", "mode")):
                matches.append(h)
    return matches


def _prompt_for_session_fields(ws, all_sessions):
    """Interactively prompt for session fields per CLI config. Returns field dict, or None if aborted."""
    from rich.console import Console
    console = Console()
    date = ws.today()
    cfg = load_config().session
    enabled = cfg.enabled_fields()

    # Load all plan data in a single call (one disk read instead of 7+)
    plan_data = ws.plans.get_start_data(date)
    plan_hints = plan_data["hints"]
    plan_hint_tracker_ids = {tid for h in plan_hints for tid in (h.get("trackers") or [])}
    tracker_mapping_hints = [
        {"title": m.get("hint_title") or m["tracker_name"], "role": m["role"], "subject": m["subject"],
         "impact": m["impact"], "mode": m["mode"], "trackers": [m["tracker_id"]]}
        for m in plan_data["tracker_mappings"]
        if m["tracker_id"] not in plan_hint_tracker_ids
    ]
    all_hints = plan_hints + tracker_mapping_hints
    sessions_with_hints = list(all_sessions) + _hints_to_sessions(all_hints)

    title = None
    role_val = None
    impact_val = None
    mode_val = None
    subject_val = None
    trackers: list[str] = []

    if "title" in enabled:
        console.print()
        console.print("[bold]I am doing/making/attending:[/bold]")
        console.print("[dim]e.g. 1:1 with Yan, Monthly Strategy Meeting[/dim]")
        chosen_title, _ = fuzzy_select(
            prompt=None,
            choices=get_title_choices(sessions_with_hints),
            escapable=True,
            slugify_new=False,
        )
        if chosen_title:
            title = chosen_title.value

    if "role" in enabled:
        console.print()
        console.print("[bold]I am performing the role of:[/bold]")
        console.print("[dim]e.g. Line Manager, Pre-Sales Engineer, Parent[/dim]")
        role, _ = fuzzy_select(None, get_weighted_field_choices(
            "role", title, sessions_with_hints,
            plan_data["roles"],
        ), escapable=True)
        role_val = role.value if role else None

    if "subject" in enabled:
        console.print()
        console.print("[bold]I am mostly focused on:[/bold]")
        console.print("[dim]e.g. John Smith, ACME Corporation, Sales Team[/dim]")
        subject, _ = fuzzy_select(None, get_weighted_field_choices(
            "subject", title, sessions_with_hints,
            plan_data["subjects"],
            context={"role": role_val},
        ), escapable=True)
        subject_val = subject.value if subject else None

    if "impact" in enabled:
        console.print()
        console.print("[bold]I hope the impact is:[/bold]")
        console.print("[dim]e.g. Career Development, New Revenue[/dim]")
        impact, _ = fuzzy_select(None, get_weighted_field_choices(
            "impact", title, sessions_with_hints,
            plan_data["impacts"],
            context={"role": role_val, "subject": subject_val},
        ), escapable=True)
        impact_val = impact.value if impact else None

    if "mode" in enabled:
        console.print()
        console.print("[bold]My primary mode is:[/bold]")
        console.print("[dim]e.g. Planning, Meeting, Testing[/dim]")
        mode, _ = fuzzy_select(None, get_weighted_field_choices(
            "mode", title, sessions_with_hints,
            plan_data["modes"],
            context={"role": role_val, "subject": subject_val, "impact": impact_val},
        ), escapable=True)
        mode_val = mode.value if mode else None

    if "trackers" in enabled:
        tracker_names = plan_data["trackers"]
        all_tracker_ids = list(tracker_names.keys())
        max_trackers = cfg.max_trackers  # 0 = unlimited

        def tracker_limit_reached():
            return max_trackers > 0 and len(trackers) >= max_trackers

        if all_tracker_ids:
            full_context = {"role": role_val, "impact": impact_val, "subject": subject_val, "mode": mode_val}

            auto_matches = _resolve_tracker(
                all_hints, role_val, subject_val, impact_val, mode_val,
                exclude=trackers,
            )
            # Flatten to a deduplicated list of suggested tracker IDs
            auto_tracker_ids = list(dict.fromkeys(
                tid for m in auto_matches for tid in (m.get("trackers") or [])
                if tid not in trackers
            ))

            console.print()
            console.print("[bold]Time spent in this session should be logged to:[/bold]")
            console.print("[dim]e.g. PROJ-123, Billable: ACME[/dim]")

            if len(auto_tracker_ids) == 1:
                # Single match: show as top suggestion, user confirms or overrides
                tid = auto_tracker_ids[0]
                name = tracker_names.get(tid, tid)
                suggested = FuzzyItem(name=name, value=tid, decoration=f"{tid} (suggested)")
                done_item = FuzzyItem(name="[No trackers]", value=None, decoration=None)
                other_ids = [] if tracker_limit_reached() else [t for t in all_tracker_ids if t != tid]
                other_choices, _ = get_weighted_tracker_choices(
                    title, sessions_with_hints, other_ids, tracker_names,
                    context=full_context, chosen_trackers=trackers,
                )
                picked, _ = fuzzy_select(
                    prompt=None,
                    choices=[suggested, done_item] + other_choices,
                    escapable=True,
                    create_new=False,
                )
                if picked and picked.value:
                    trackers.append(picked.value)

            elif len(auto_tracker_ids) > 1 and not tracker_limit_reached():
                # Multiple matches: prompt from the matching subset first
                auto_subset = [tid for tid in all_tracker_ids if tid in auto_tracker_ids]
                while not tracker_limit_reached():
                    remaining_subset = [t for t in auto_subset if t not in trackers]
                    if not remaining_subset:
                        break
                    weighted, has_correlated = get_weighted_tracker_choices(
                        title, sessions_with_hints, remaining_subset, tracker_names,
                        context=full_context, chosen_trackers=trackers,
                    )
                    done_label = "[No trackers]" if not trackers else "[Done]"
                    done_item = FuzzyItem(name=done_label, value=None, decoration=None)
                    choices = weighted + [done_item] if has_correlated else [done_item] + weighted
                    picked, _ = fuzzy_select(prompt=None, choices=choices, escapable=True, create_new=False)
                    if picked and picked.value:
                        trackers.append(picked.value)
                    else:
                        break

            # Allow adding more (or full manual selection if no auto-match)
            while not tracker_limit_reached():
                if all(t in trackers for t in all_tracker_ids):
                    break

                weighted, has_correlated = get_weighted_tracker_choices(
                    title, sessions_with_hints, all_tracker_ids, tracker_names,
                    context=full_context, chosen_trackers=trackers,
                )
                done_label = "[No trackers]" if not trackers else "[Done]"
                done_item = FuzzyItem(name=done_label, value=None, decoration=None)
                choices = weighted + [done_item] if has_correlated else [done_item] + weighted

                picked, _ = fuzzy_select(prompt=None, choices=choices, escapable=True, create_new=False)
                if picked and picked.value:
                    trackers.append(picked.value)
                else:
                    break

    return title, role_val, impact_val, mode_val, subject_val, trackers


@app.callback(invoke_without_command=True)
def start(
    ctx: typer.Context,
    since: str = typer.Option(None, "--since", help="Start time (e.g., '14:30', 'now')"),
    continue_from_last: bool = typer.Option(False, "--continue", "-c", help="Start at the end of the previous session"),
    concurrent: bool = typer.Option(False, "--concurrent", help="Start alongside any active sessions without stopping them"),
):
    """Start a new task or activity."""
    try:
        ws: Workspace = ctx.obj
        date = ws.today()

        if continue_from_last:
            log = ws.logs.get_log(date)
            if not log.timeline:
                typer.echo("No previous session found to continue from", err=True)
                raise typer.Exit(1)
            last_session = log.timeline[-1]
            if last_session.end is None:
                typer.echo("Previous session is still active", err=True)
                raise typer.Exit(1)
            start_time = last_session.end
        elif since:
            start_time = ws.parse_natural_datetime(since)
        else:
            start_time = ws.now()

        # Gather recent historical sessions for weighted choices (last 90 days is plenty)
        all_sessions = []
        for log in ws.logs.list_logs_recent(90):
            all_sessions.extend(log.timeline)

        title, role, impact, mode, subject, trackers = _prompt_for_session_fields(ws, all_sessions)

        cfg = load_config().session
        note = input("? Note for this session (optional): ") if cfg.note else None

        # For sequential start (default), stop any active sessions first
        if not concurrent:
            log = ws.logs.get_log(date)
            if log.active_sessions():
                if since:
                    updated_log = log.stop_all_active_sessions(start_time)
                    trackers = ws.plans.get_trackers(date)
                    ws.logs.write_log(updated_log, trackers)
                else:
                    ws.logs.stop_all_active_sessions()

        ws.logs.start_session(
            title=title,
            role=role,
            impact=impact,
            mode=mode,
            subject=subject,
            trackers=trackers,
            start_time=start_time,
            note=note if note else None,
        )
        typer.echo(f"Started '{title}' at {start_time.strftime('%H:%M')}")
    except Exception as e:
        typer.echo(f"Error starting session: {e}", err=True)
        raise typer.Exit(1)
