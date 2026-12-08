"""Local, read-only ResolveAI dashboard for Bank LLC's saved Sheets records."""

from html import escape
from hashlib import sha256
import re
import time

import streamlit as st

from complaint_router.dashboard import (
    DashboardReadError, STATUSES, category_counts, complaint_category, complaint_subject,
    filter_cases, filter_complaints, load_dashboard, redact_addresses,
    EASTERN, filter_case_scope, parsed_time, recent_activity, routing_label, time_to_route,
)
from complaint_router.routing_policy import TEAMS

st.set_page_config(page_title="ResolveAI · Bank LLC", page_icon="🛡️", layout="wide")
st.markdown("""
<style>
:root { color-scheme: light; }
[data-testid="stHeader"] { background: transparent; }
[data-testid="stMainBlockContainer"] { max-width: 1440px; padding-top: 2.5rem; padding-bottom: 3rem; }
.workspace-title { display:flex; flex-wrap:wrap; gap:12px; justify-content:space-between;
  align-items:center; padding: 15px 22px; background:#14243e; color:#fff; border-radius:14px; }
.brand { font-weight:750; font-size:22px; letter-spacing:-.35px; }
.workspace { color:#d7e6f8; font-size:14px; }
.stat-card { background:#fff; border:1px solid #d8e2ef; border-radius:12px; padding:16px 18px;
  height:90px; box-sizing:border-box; color:#273a57; }
.stat-card.selected { background:#eaf1ff; border-color:#545cce; }
.stat-label { display:flex; justify-content:space-between; font-size:14px; font-weight:600; }
.stat-number { font-size:30px; font-weight:750; line-height:1.3; }
.stat-icon { color:#5159c4; }
[class*="st-key-stat_"] { position:relative; }
[class*="st-key-stat_"] [data-testid="stElementContainer"]:has([data-testid="stButton"]) {
  position:absolute; inset:0; z-index:2; margin:0; }
[class*="st-key-stat_"] [data-testid="stButton"], [class*="st-key-stat_"] button { width:100%; height:90px; }
[class*="st-key-stat_"] button { opacity:0; cursor:pointer; }
[class*="st-key-stat_"]:hover .stat-card { border-color:#545cce; }
[class*="st-key-stat_"]:focus-within { outline:3px solid #545cce; border-radius:12px; }
.st-key-complaints_panel, .st-key-case_detail { background:#fff; border:1px solid #d8e2ef;
  border-radius:14px; padding:18px; }
.st-key-case_detail [data-testid="stText"] { white-space:pre-wrap; overflow-wrap:anywhere; }
.case-id { color:#4b5a70; font:12px ui-monospace,monospace; overflow-wrap:anywhere; }
.case-action { background:#eaf1ff; color:#192c4b; padding:12px 14px; border-radius:9px; overflow-wrap:anywhere; }
.team-load { display:flex; flex-wrap:wrap; gap:8px; }
.team-load span { background:#e7edf7; color:#223653; padding:5px 10px; border-radius:7px; font-size:13px; }
.queue-count { color:#4b5a70; font-size:13px; }
.st-key-activity_feed button { text-align:left; justify-content:flex-start; height:auto; }
@media(max-width:820px) {
  [data-testid="stMainBlockContainer"] { padding-left:16px; padding-right:16px; }
  .st-key-workspace_columns > [data-testid="stHorizontalBlock"] { flex-wrap:wrap; }
  .st-key-workspace_columns > [data-testid="stHorizontalBlock"] > [data-testid="stColumn"] {
    width:100%; min-width:100%; flex:1 1 100%; }
}
</style>
<div class="workspace-title"><div class="brand">ResolveAI</div><div class="workspace">Bank LLC · Complaint operations</div></div>
""", unsafe_allow_html=True)
st.title("Complaint dashboard")



def text(value):
    return escape(redact_addresses(value))


def safe_rows(rows, columns):
    return [{name: redact_addresses(row.get(name, "")) for name in columns} for row in rows]


def choose_category(category):
    st.session_state.complaint_category = category


def request_refresh():
    st.session_state.dashboard_force_read = True


def select_event(case_id):
    st.session_state.selected_case = case_id


def render_activity_and_chart(cases):
    import altair as alt

    chart, activity = st.columns([1, 1], gap="large")
    with chart:
        st.subheader("Time to route · Live cases only")
        values = time_to_route(cases)
        if values:
            plot = alt.Chart(alt.Data(values=values)).mark_bar(color="#545cce", cornerRadiusEnd=3).encode(
                x=alt.X("Minutes to route:Q", title="Minutes to first confirmed assignment"),
                y=alt.Y("Case ID:N", title=None, sort="-x", axis=alt.Axis(labelLimit=110)),
                tooltip=["Case ID:N", "Team:N", alt.Tooltip("Minutes to route:Q", format=".2f")],
            ).properties(height=max(180, min(360, len(values) * 30)))
            st.altair_chart(plot)
        else:
            st.info("No valid first-assignment timing in this selection.")
        st.caption("Original complaint receipt → first confirmed send. Updates do not restart the clock; missing or invalid timing is omitted.")
    with activity:
        with st.container(key="activity_feed"):
            st.subheader("Recent activity")
            events = recent_activity(cases)
            for event in events:
                when = parsed_time(event["time"]).astimezone(EASTERN).strftime("%b %d, %Y · %I:%M %p %Z")
                label = f"{when} · {event['Event']}\n{event['Case ID']} · {event['Team']}"
                st.button(label, key="activity_" + event["key"], on_click=select_event,
                          args=(event["Case ID"],), width="stretch")
            if not events:
                st.info("No recorded activity in this selection.")
            st.caption("Five latest saved receipt/send events. Select an event to open its case.")


def render_card(category, label, count, icon):
    selected = st.session_state.get("complaint_category", "All") == category
    key = {"All": "total", "Credit Card": "credit", "Loan": "loan", "Banking": "banking"}[category]
    with st.container(key="stat_" + key):
        css = "stat-card" + (" total" if category == "All" else "") + (" selected" if selected else "")
        st.markdown(f'<div class="{css}"><div class="stat-label">{label}<span class="stat-icon" aria-hidden="true">{icon}</span></div>'
                    f'<div class="stat-number">{count}</div></div>', unsafe_allow_html=True)
        st.button(f"{label}: {count}", key="choose_" + key, on_click=choose_category, args=(category,), width="stretch")


PAGE_SIZE = 12


def select_queue_row(key, ids):
    rows = st.session_state[key].selection.rows
    if rows and 0 <= rows[0] < len(ids):
        select_event(ids[rows[0]])


def render_queue(cases, total):
    page_count = max(1, (len(cases) + PAGE_SIZE - 1) // PAGE_SIZE)
    scope = tuple(case["Case ID"] for case in cases)
    # Filter changes return to page one. Refreshes preserve the current page.
    filters = tuple(str(st.session_state.get(key)) for key in (
        "complaint_category", "complaint_search", "complaint_dates", "case_status_filter",
        "routing_team", "routing_status", "source_filter",
    ))
    if st.session_state.get("queue_filters") != filters:
        st.session_state.queue_page = 1
        st.session_state.queue_filters = filters
    if st.session_state.get("queue_page", 1) > page_count:
        st.session_state.queue_page = page_count
    if page_count > 1:
        page = st.number_input("Page", 1, page_count, step=1, key="queue_page")
    else:
        page = 1
    offset = (page - 1) * PAGE_SIZE
    visible = cases[offset:offset + PAGE_SIZE]
    if visible:
        ids = scope[offset:offset + PAGE_SIZE]
        key = "case_queue_" + sha256(repr(ids).encode()).hexdigest()
        records = [
            {"Complaint": redact_addresses(complaint_subject(case)), "Team": case["Team"],
             "Routing": routing_label(case), "Source": case.get("Source", "Live")}
            for case in visible
        ]
        st.dataframe(records, hide_index=True, width="stretch", key=key,
                     column_config={"Complaint": st.column_config.TextColumn(width="large")},
                     height="auto", on_select=lambda: select_queue_row(key, ids),
                     selection_mode="single-row")
    else:
        st.info("No complaints match these filters.")
    st.markdown(
        f'<div class="queue-count">Showing {len(cases)} of {total} complaints'
        + (f' · Rows {offset + 1}–{offset + len(visible)} · Page {page} of {page_count}' if visible else "")
        + '</div>', unsafe_allow_html=True,
    )


PLAN_HEADING = re.compile(
    r"(?im)^ *(What the evidence supports|What remains unverified|"
    r"Actions the team can take now|What to verify|"
    r"Only if the issue is confirmed after verification|"
    r"Draft customer reply[^:\n]*|Preventive recommendation|Cited record IDs) *: *"
)


def plan_sections(plan):
    matches = list(PLAN_HEADING.finditer(plan))
    if not matches:
        return [("", plan)]
    sections = [("", plan[:matches[0].start()].strip())]
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(plan)
        sections.append((match.group(1), plan[match.end():end].strip()))
    return [(heading, body) for heading, body in sections if body]


def render_plan(sections):
    with st.container(border=True):
        for heading, body in sections:
            if heading:
                st.markdown(f"<strong>{text(heading)}</strong>", unsafe_allow_html=True)
            st.text(body)


def render_case_detail(case):
    st.subheader("Case detail")
    if case is None:
        st.info("Select a row in the queue or use the case selector to open a complaint.")
        return

    st.markdown(f'<div class="case-id">{text(case["Case ID"])}</div>', unsafe_allow_html=True)
    st.text(redact_addresses(complaint_subject(case)))
    st.text(f"Classification: {complaint_category(case)} · Receiving team: {case['Team']}")
    st.text(f"Issue: {redact_addresses(case['Issue']) or 'Not classified'} · Case status: {case['Case status']}")
    st.text(f"Routing status: {case['Status']}")
    if routing_label(case) == "Update pending":
        st.info("A newer follow-up is waiting. Earlier confirmed delivery remains in history.")
    st.caption(f"{case.get('Source', 'Live')} · {redact_addresses(case['Reason'])}")

    st.markdown("**Complaint summary**")
    st.text(redact_addresses(case["Summary"]) or "Not classified yet.")
    if case["Status"] == "Awaiting classification" and case["Summary"]:
        st.info("The saved summary predates a newer linked email awaiting classification.")

    if case.get("Severity") or case.get("Potential Compliance Risk"):
        st.markdown("**Triage**")
        st.text(f"Severity: {redact_addresses(case.get('Severity') or 'Unknown')} · "
                f"Potential compliance risk: {redact_addresses(case.get('Potential Compliance Risk') or 'Unknown')}")
        st.text(f"Review required: {redact_addresses(case.get('Review Required') or 'Not recorded')}")
        if case.get("Triage Reason"):
            st.caption(redact_addresses(case["Triage Reason"]))

    st.markdown("**Resolution plan**")
    plan = redact_addresses(case.get("Draft Resolution Plan") or "").strip()
    if plan:
        st.caption("Agent 3 proposal for human review.")
        if not case.get("Plan current"):
            st.info("The plan’s coverage of the latest linked messages could not be verified.")
        if case.get("Lookup Status"):
            st.text(f"Evidence lookup: {redact_addresses(case['Lookup Status'])}")
        if case.get("Cited Record IDs"):
            st.text(f"Cited records: {redact_addresses(case['Cited Record IDs'])}")
        sections = plan_sections(plan)
        actions = next((body for heading, body in sections if heading.casefold() == "actions the team can take now"), "")
        first_action = re.split(r"\n(?= *[-•] | *\d+[.)] )", actions, maxsplit=1)[0]
        if first_action and case.get("Plan current"):
            first_action = re.sub(r"^ *(?:[-•]|\d+[.)]) +", "", first_action)
            st.markdown(f'<div class="case-action"><b>Suggested next action</b><br>{text(first_action)}</div>',
                        unsafe_allow_html=True)
        with st.expander("Read resolution steps", expanded=True):
            render_plan(sections)
    else:
        st.caption("No resolution plan saved for this case.")

    with st.expander("Evidence and assignment history"):
        st.markdown("**Supporting evidence**")
        st.text(redact_addresses(case["Evidence"]) or "No evidence saved yet.")
        st.caption("Evidence Gmail message ID: " + (case["Evidence Message ID"] or "Not recorded"))
        st.markdown(f"**Linked emails · {len(case['emails'])}**")
        st.dataframe(safe_rows(case["emails"], ["Gmail Message ID", "Received Time", "Subject", "Intake Decision"]),
                     hide_index=True, width="stretch")
        st.markdown("**Team assignments**")
        if case["assignments"]:
            st.dataframe(safe_rows(case["assignments"], ["Team", "Delivery Status", "Sent Time",
                         "Gmail Sent-Message ID", "Classified Message IDs", "Reason"]), hide_index=True, width="stretch")
        else:
            st.caption("No saved assignment attempts for this case.")


@st.fragment(run_every=15)
def dashboard():
    manual = st.session_state.pop("dashboard_force_read", False)
    now = time.monotonic()
    if manual or "dashboard_last_attempt" not in st.session_state or now - st.session_state.dashboard_last_attempt >= 14:
        st.session_state.dashboard_last_attempt = now
        try:
            st.session_state.dashboard_data = load_dashboard()
            st.session_state.dashboard_error = ""
        except Exception as error:
            if isinstance(error, DashboardReadError):
                detail = str(error)
            else:
                status = getattr(getattr(error, "resp", None), "status", None)
                detail = f"HTTP {status}" if status else type(error).__name__
            st.session_state.dashboard_error = f"Sheets read failed: {detail}. Check local configuration and existing Sheets authorization."
    if st.session_state.get("dashboard_error"):
        st.error(st.session_state.dashboard_error)
        if st.session_state.get("dashboard_data"):
            st.warning("Showing the last successful snapshot. It may be out of date.")
    data = st.session_state.get("dashboard_data")
    if data is None:
        st.info("No successful Sheets read yet. A read error is not an empty workbook.")
        st.button("Refresh", key="refresh", on_click=request_refresh, help="Read saved Sheets data only")
        return
    if "complaint_category" not in st.session_state:
        st.session_state.complaint_category = "All"
    source_counts = {source: sum(case.get("Source", "Live") == source for case in data.cases)
                     for source in ("Live", "Synthetic demo")}
    st.caption(f"{source_counts['Live']} live cases · {source_counts['Synthetic demo']} synthetic demo cases")

    # Cards summarize the date and lifecycle scope across products.
    with st.expander("Additional filters", expanded=False):
        date_col, status_col, route_col = st.columns([2, 1, 1])
        dates = date_col.date_input("Original complaint date · Eastern", value=(), format="MM/DD/YYYY", key="complaint_dates")
        case_status = status_col.selectbox("Case status", ["All", "Open", "Resolved"], key="case_status_filter")
        status = route_col.selectbox("Routing status", ["All statuses", *STATUSES], key="routing_status")
    start = dates[0] if dates else None
    end = dates[-1] if dates else None
    scoped = filter_case_scope(data.cases, start, end, case_status)
    counts = category_counts(scoped)
    cards = (("All", "Total complaints", "◈"), ("Credit Card", "Credit Card", "▣"),
             ("Loan", "Loan", "◷"), ("Banking", "Banking", "▥"))
    for column, (category, label, icon) in zip(st.columns(4), cards):
        with column:
            render_card(category, label, counts[category], icon)

    st.markdown("**Cases by team**")
    st.markdown('<div class="team-load">' + ''.join(
        f'<span>{text(team)} <b>{sum(case["Team"] == team for case in scoped)}</b></span>'
        for team in (*TEAMS.values(), "Unassigned")
    ) + '</div>', unsafe_allow_html=True)

    with st.container(key="workspace_columns"):
        queue, detail = st.columns([3, 2], gap="medium")
        with queue, st.container(key="complaints_panel"):
            heading, refresh = st.columns([3, 1])
            heading.subheader("Case queue")
            refresh.button("Refresh", key="refresh", on_click=request_refresh, help="Read saved Sheets data only")
            search = st.text_input("Search complaints", placeholder="Case ID or email subject", key="complaint_search")
            category_col, team_col, source_col = st.columns(3)
            category = category_col.selectbox("Category", ["All", "Credit Card", "Loan", "Banking"], key="complaint_category")
            team = team_col.selectbox("Team", ["All teams", *TEAMS.values(), "Unassigned"], key="routing_team")
            source = source_col.selectbox("Source", ["All sources", *source_counts], key="source_filter")
            cases = filter_complaints(filter_cases(scoped, team, status), category, search)
            cases = [case for case in cases if source == "All sources" or case.get("Source", "Live") == source]
            cases.sort(key=lambda case: (case.get("Latest activity") or "", case["Case ID"]), reverse=True)
            by_id = {case["Case ID"]: case for case in cases}
            if st.session_state.get("selected_case") not in by_id:
                st.session_state.selected_case = None
            selected = st.selectbox("Open case detail", list(by_id), index=None,
                                    placeholder="Find a case by ID or subject", key="selected_case",
                                    format_func=lambda case_id: f"{redact_addresses(complaint_subject(by_id[case_id]))} · {case_id}")
            render_queue(cases, counts["All"])
        with detail, st.container(key="case_detail"):
            render_case_detail(by_id.get(selected))

    with st.expander("Routing analytics and recent activity"):
        render_activity_and_chart(cases)
    with st.expander("Team routing overview"):
        st.caption("Workbook totals across all cases.")
        for column, (label, value) in zip(st.columns(4), data.metrics.items()):
            column.metric(label, value)
        for column, (team, count) in zip(st.columns(3), data.team_counts.items()):
            column.metric(team, count)
        st.caption("Confirmed assignments are counted once per case.")
    st.caption(f"Last successful data refresh: {data.refreshed_at} · Read-only Google Sheets view")
    st.caption(f"Last recorded activity: {data.last_activity or 'None recorded'} · No worker heartbeat is available.")


dashboard()
