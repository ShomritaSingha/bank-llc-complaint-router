"""Local, read-only ResolveAI dashboard for Bank LLC's saved Sheets records."""

from html import escape
import re

import streamlit as st

from complaint_router.dashboard import (
    DashboardRefresh, STATUSES, category_counts, complaint_category, complaint_subject,
    filter_cases, filter_complaints, load_dashboard, redact_addresses,
    EASTERN, filter_case_scope, parsed_time, recent_activity, routing_label, status_counts,
    case_key, source_label, team_case_counts, latest_live_route,
)
from complaint_router.routing_policy import TEAMS

st.set_page_config(page_title="ResolveAI · Bank LLC", page_icon="🛡️", layout="wide")
st.markdown("""
<style>
:root { color-scheme: light; }
.stApp { background: #eef3ed; color: #203d32; }
[data-testid="stHeader"] { background: transparent; height: 0; }
[data-testid="stToolbar"] { display:none; }
[data-testid="stMainBlockContainer"] { max-width: 1120px; padding-top: 0; padding-bottom: 3rem; }
h1,h2,h3 { color: #173f30 !important; }
h1 { font-size: 2rem !important; margin-bottom: 0 !important; }
.brand-bar { background: #163e2e; color: white; width: 100vw; margin-left: calc(50% - 50vw);
  padding: 23px max(24px, calc((100vw - 1056px)/2)); margin-bottom: 30px; box-sizing: border-box;
  display:flex; gap:16px; align-items:center; }
.brand-name { font-size:27px; font-weight:750; letter-spacing:-.7px; line-height:1.15; }
.brand-subtitle { color:#ceded2; font-size:13px; margin-top:5px; }
.page-description { color:#384e40; margin: 2px 0 24px; font-size:15px; }
.stat-card { background:white; border:1px solid #d7e2d7; border-radius:14px; padding:22px 25px;
  height:132px; box-sizing:border-box; box-shadow:0 2px 5px #183d2a04; }
.stat-card.total { background:#204d39; color:white; border-color:#204d39; }
.stat-card.selected { outline:3px solid #678c69; outline-offset:2px; }
.stat-card:hover { box-shadow:0 3px 12px #183d2a15; }
.stat-label { display:flex; justify-content:space-between; align-items:center; font-size:15px; font-weight:600; }
.stat-number { font-size:38px; font-weight:700; line-height:1.3; margin-top:8px; }
.stat-icon { background:#e9f0e8; border-radius:8px; padding:3px 9px; font-size:19px; color:#466e50; }
.total .stat-icon { background:#ffffff17; color:#e0eddf; }
[class*="st-key-stat_"] { position:relative; }
.st-key-stat_loan, .st-key-stat_banking { margin-top:16px; }
[class*="st-key-stat_"] [data-testid="stElementContainer"]:has([data-testid="stButton"]) {
  position:absolute; inset:0; z-index:2; margin:0; }
[class*="st-key-stat_"] [data-testid="stButton"], [class*="st-key-stat_"] button { width:100%; height:132px; }
[class*="st-key-stat_"] button { opacity:0; cursor:pointer; }
[class*="st-key-stat_"]:focus-within { outline:3px solid #17563b; border-radius:14px; }
.st-key-complaints_panel, .st-key-case_detail { background:white; border:1px solid #d7e2d7;
  border-radius:14px; padding:23px; margin-top:20px; }
.complaint-table { width:100%; border-collapse:collapse; font-size:14px; table-layout:fixed; margin-top:14px; }
.complaint-table th { text-align:left; color:#384e40; background:#f5f8f3; padding:13px 12px;
  border-bottom:1px solid #dfe7dd; font-size:12px; font-weight:650; }
.complaint-table td { padding:16px 12px; border-bottom:1px solid #edf1eb; color:#304c3b; overflow-wrap:anywhere; }
.complaint-table th:first-child { width:36%; } .complaint-table th:last-child { width:22%; }
.case-reference { font-family:ui-monospace,monospace; font-size:12px; }
.badge { display:inline-block; padding:5px 12px; border-radius:20px; font-size:12px; font-weight:650; white-space:nowrap; }
.badge.credit { background:#e7efdf; color:#476138; } .badge.loan { background:#f7eedc; color:#624411; }
.badge.banking { background:#e1edf0; color:#254e59; } .badge.other { background:#ecefea; color:#374b39; }
.table-count { color:#384e40; font-size:12px; padding-top:13px; }
.status-strip { display:flex; flex-wrap:wrap; gap:18px; margin:22px 0 4px; color:#42614c; font-size:12px; }
.status-group { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
.status-group strong { margin-right:4px; }
.status-count { background:#e0eadd; border:1px solid #d0dfcd; border-radius:18px; padding:5px 10px; }
.badge.routed { background:#dcebdd; color:#2d693d; } .badge.pending { background:#fbefda; color:#624411; }
.complaint-table th:first-child { width:30%; } .complaint-table th:last-child { width:21%; }
.st-key-activity_feed button { text-align:left; justify-content:flex-start; height:auto; min-height:62px; }
[class*="st-key-queue_case_"] button { text-align:left; justify-content:flex-start; }
.st-key-case_detail [data-testid="stText"] pre { white-space:pre-wrap; overflow-wrap:anywhere; }
.complaint-table td:last-child .badge { white-space:normal; }
[data-testid="stButton"] button { color:#172f24; background:#edf4ee; border:1px solid #526c59; }
[data-testid="stButton"] button:hover, [data-testid="stButton"] button:active {
  color:white; background:#204d39; }
[data-testid="stButton"] button:disabled { color:#46534b; background:#e3e8e4; opacity:1; }
[data-testid="stButton"] button p { color:inherit; }
[data-testid="stCaptionContainer"] { color:#384e40; }
@media(max-width:640px) {
  [data-testid="stMainBlockContainer"] { padding-left:16px; padding-right:16px; }
  [data-testid="stHorizontalBlock"] { flex-wrap:wrap; }
  [data-testid="stColumn"] { width:100% !important; min-width:100% !important; flex:1 1 100% !important; }
  .brand-bar { padding:21px 20px; } .st-key-complaints_panel, .st-key-case_detail { padding:15px; }
  .complaint-table { font-size:12px; } .complaint-table th,.complaint-table td { padding:12px 6px; }
  .badge { padding:4px 7px; font-size:11px; } .case-reference { font-size:10px; }
  .st-key-stat_banking { margin-top:0; }
}
</style>
<div class="brand-bar"><svg width="34" height="40" viewBox="0 0 32 38" aria-hidden="true">
<path d="M16 2 29 7v11c0 8-6 14-13 18C9 32 3 26 3 18V7Z" fill="none" stroke="#e1eddf" stroke-width="2"/>
<path d="m10 18 4 4 8-9" fill="none" stroke="#e1eddf" stroke-width="2"/></svg>
<div><div class="brand-name">ResolveAI</div><div class="brand-subtitle">Intelligent complaint classification</div></div></div>
""", unsafe_allow_html=True)
st.title("Complaint dashboard")
st.markdown('<p class="page-description">Overview of automatically classified financial complaints.</p>', unsafe_allow_html=True)


def text(value):
    return escape(redact_addresses(value))


def safe_rows(rows, columns):
    return [{name: redact_addresses(row.get(name, "")) for name in columns} for row in rows]


PAGE_SIZE = 5


def choose_category(category):
    st.session_state.complaint_category = category


def request_refresh():
    st.session_state.dashboard_force_read = True


def clear_filters():
    for key, value in {"complaint_dates": (), "case_status_filter": "All", "complaint_category": "All",
                       "complaint_search": "", "routing_team": "All teams", "routing_status": "All statuses",
                       "source_filter": "All sources", "selected_case": None, "queue_page": 1}.items():
        st.session_state[key] = value


def select_event(key):
    st.session_state.selected_case = key


def step_page(delta):
    st.session_state.queue_page = max(1, st.session_state.get("queue_page", 1) + delta)


def render_activity(cases):
    with st.container(key="activity_feed"):
        st.subheader("Recent activity")
        events = recent_activity(cases)
        for event in events:
            when = parsed_time(event["time"]).astimezone(EASTERN).strftime("%b %d, %Y · %I:%M %p %Z")
            label = f"{when} · {event['Event']}\n{event['Case ID']} · {event['Team']} · {event['Source']}"
            st.button(label, key="activity_" + event["key"], on_click=select_event,
                      args=(event["Case key"],), width="stretch")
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


def render_queue(cases, total, filters):
    pages = max(1, (len(cases) + PAGE_SIZE - 1) // PAGE_SIZE)
    if st.session_state.get("queue_filters") != filters:
        st.session_state.queue_page = 1
        st.session_state.queue_filters = filters
    page = min(pages, max(1, st.session_state.get("queue_page", 1)))
    st.session_state.queue_page = page
    previous, indicator, following = st.columns([1, 2, 1])
    previous.button("Previous", key="previous_page", disabled=page == 1, on_click=step_page, args=(-1,))
    indicator.caption(f"Page {page} of {pages}")
    following.button("Next", key="next_page", disabled=page == pages, on_click=step_page, args=(1,))
    offset = (page - 1) * PAGE_SIZE
    visible = cases[offset:offset + PAGE_SIZE]
    for case in visible:
        key = case_key(case)
        with st.container(key="queue_case_" + key, border=True):
            st.button(case["Case ID"], key="open_" + key, on_click=select_event, args=(key,), width="stretch",
                      type="primary" if key == st.session_state.get("selected_case") else "secondary")
            st.markdown(f"<strong>{text(complaint_subject(case))}</strong>", unsafe_allow_html=True)
            st.caption(f"{source_label(case)} · {complaint_category(case)} · {case['Team']} · {routing_label(case)}")
    if not visible:
        st.info("No complaints match these filters.")
    st.markdown(f'<div class="table-count">Showing {len(cases)} of {total} complaints' +
                (f' · Rows {offset + 1}–{offset + len(visible)}' if visible else '') + '</div>', unsafe_allow_html=True)


PLAN_HEADING = re.compile(
    r"(?im)^ *(What the evidence supports|What remains unverified|Read-only synthetic lookup evidence|"
    r"Actions the team can take now|What to verify|Only if the issue is confirmed after verification|"
    r"Draft customer reply[^:\n]*|Preventive recommendation|Cited record IDs) *: *"
)


def render_plan(plan):
    matches = list(PLAN_HEADING.finditer(plan))
    if not matches:
        st.text(plan)
        return
    if plan[:matches[0].start()].strip():
        st.text(plan[:matches[0].start()].strip())
    for i, match in enumerate(matches):
        if match.group(1).casefold() == "read-only synthetic lookup evidence":
            continue  # Full lookup evidence is available in the collapsed history.
        end = matches[i + 1].start() if i + 1 < len(matches) else len(plan)
        st.markdown("<strong>" + text(match.group(1)) + "</strong>", unsafe_allow_html=True)
        st.text(plan[match.end():end].strip() or "Not recorded")


def recorded(value):
    return redact_addresses(value) if value not in (None, "", "Not classified", "Unassigned") else "Not recorded"


def render_case_detail(case):
    with st.container(key="case_detail"):
        st.subheader("Case detail")
        if case is None:
            st.info("Select a case ID to view its saved details.")
            return
        st.text(case["Case ID"])
        st.caption("Source: " + source_label(case))
        st.text(f"Classification: {complaint_category(case)} · Receiving team: {recorded(case.get('Team'))}")
        st.text(f"Product: {recorded(case.get('Product'))}")
        st.text(f"Issue: {recorded(case.get('Issue'))}")
        st.text(f"Case status: {recorded(case.get('Case status'))}")
        st.text(f"Routing status: {recorded(case.get('Status'))} · {recorded(case.get('Reason'))}")
        if routing_label(case) == "Update pending":
            st.info("Update pending: a newer follow-up is waiting. Earlier confirmed delivery remains in history.")
        st.markdown("**Summary**")
        st.text(recorded(case.get("Summary")))
        st.markdown("**Triage**")
        for label in ("Severity", "Potential Compliance Risk", "Review Required"):
            st.text(f"{label}: {recorded(case.get(label))}")
        st.markdown("**Agent 3 resolution steps**")
        st.caption("Draft · Requires human review.")
        plan = redact_addresses(case.get("Draft Resolution Plan") or "")
        render_plan(plan if plan.strip() else "Not recorded")
        st.text("Cited record IDs: " + recorded(case.get("Cited Record IDs")))
        if plan.strip() and not case.get("Plan current"):
            st.info("Coverage of the latest linked messages by this saved draft could not be verified.")
        with st.expander("Evidence and assignment history", expanded=False):
            st.markdown("**Supporting evidence**")
            st.text(recorded(case.get("Evidence")))
            st.caption("Evidence Gmail message ID: " + recorded(case.get("Evidence Message ID")))
            st.text("Triage rationale: " + recorded(case.get("Triage Reason")))
            st.text("Lookup status: " + recorded(case.get("Lookup Status")))
            st.text(recorded(case.get("Lookup Evidence")))
            st.markdown(f"**Linked emails · {len(case['emails'])} messages → one case ID**")
            st.dataframe(safe_rows(case["emails"], ["Gmail Message ID", "Received Time", "Subject", "Intake Decision"]), hide_index=True, width="stretch")
            st.markdown("**Team assignment history**")
            st.dataframe(safe_rows(case["assignments"], ["Team", "Delivery Status", "Sent Time", "Gmail Sent-Message ID", "Classified Message IDs", "Reason"]), hide_index=True, width="stretch")
            confirmed = case["confirmed"][-1] if case["confirmed"] else None
            st.caption("Latest confirmed send time: " + confirmed["Sent Time"] if confirmed else "Not recorded")


def render_complaints(data):
    if "complaint_category" not in st.session_state:
        st.session_state.complaint_category = "All"
    st.button("Clear filters", key="clear_filters", on_click=clear_filters)
    dates_column, case_status_column = st.columns([2, 1])
    dates = dates_column.date_input("Original complaint date · Eastern", value=(), format="MM/DD/YYYY", key="complaint_dates")
    case_status = case_status_column.selectbox("Case status", ["All", "Open", "Resolved"], key="case_status_filter")
    start, end = (dates[0], dates[-1]) if dates else (None, None)
    scoped = filter_case_scope(data.cases, start, end, case_status)
    counts = category_counts(scoped)
    for pair in (("All", "Total complaints", "◈", "Credit Card", "Credit Card", "▣"),
                 ("Loan", "Loan", "◷", "Banking", "Banking", "▥")):
        left, right = st.columns(2, gap="medium")
        with left:
            render_card(pair[0], pair[1], counts[pair[0]], pair[2])
        with right:
            render_card(pair[3], pair[4], counts[pair[3]], pair[5])
    groups = status_counts(scoped)
    st.markdown('<div class="status-strip">' + ''.join(
        f'<div class="status-group"><strong>{group}</strong>' + ''.join(
            f'<span class="status-count">{label} <b>{count}</b></span>' for label, count in values.items()) + '</div>'
        for group, values in groups.items()) + '</div>', unsafe_allow_html=True)
    with st.container(key="complaints_panel"):
        heading, refresh = st.columns([6, 1])
        with heading:
            st.subheader("Classified complaints")
        with refresh:
            st.button("Refresh", key="refresh", on_click=request_refresh, help="Check the shared snapshot; Sheets reads are limited to once per minute")
        search = st.text_input("Search complaints", placeholder="Search by case ID or email subject…", key="complaint_search")
        category = st.selectbox("Category", ["All", "Credit Card", "Loan", "Banking"], key="complaint_category")
        team_col, status_col, source_col = st.columns(3)
        team = team_col.selectbox("Team", ["All teams", *TEAMS.values(), "Unassigned"], key="routing_team")
        status = status_col.selectbox("Routing status", ["All statuses", *STATUSES], key="routing_status")
        source = source_col.selectbox("Source", ["All sources", "Live", "Synthetic demo"], key="source_filter")
        cases = filter_cases(filter_complaints(scoped, category, search), team, status)
        cases = [case for case in cases if source == "All sources" or source_label(case) == source]
        filters = (str(dates), case_status, search, category, team, status, source)
        render_queue(cases, counts["All"], filters)
        render_activity(cases)
    selected = st.session_state.get("selected_case")
    render_case_detail(next((case for case in cases if case_key(case) == selected), None))
    with st.expander("Team routing overview"):
        st.caption("Combined workbook totals; team case counts respect the date and case-status scope.")
        for column, (label, value) in zip(st.columns(4), data.metrics.items()):
            column.metric(label, value)
        queue_counts = team_case_counts(scoped)
        for column, assigned_team in zip(st.columns(3), TEAMS.values()):
            column.metric(assigned_team, queue_counts[assigned_team])
        st.caption(f"Unassigned: {queue_counts['Unassigned']} · Confirmed assignments by team: " +
                   " · ".join(f"{assigned_team}: {count}" for assigned_team, count in data.team_counts.items()))
        st.dataframe(safe_rows(cases, ["Case ID", "Source", "Product", "Issue", "Summary", "Team", "Latest activity", "Status", "Reason"]), hide_index=True, width="stretch")


def render_routing(cases):
    st.subheader("Latest live case’s first confirmed team send")
    result = latest_live_route(cases)
    if result is None:
        st.info("Not recorded")
        return
    st.text("Case ID: " + result["Case ID"])
    st.text("Assigned team: " + result["Team"])
    st.text("Original receipt: " + result["Received Time"])
    st.text("First confirmed team send: " + result["Sent Time"])
    st.metric("Elapsed time from receipt", f"{result['Minutes to route']:.2f} min")
    st.caption("Live cases only. Uses each case’s first confirmed assignment; synthetic cases and follow-up sends are excluded.")


@st.cache_resource
def shared_refresh():
    return DashboardRefresh()


@st.fragment(run_every=15)
def dashboard():
    st.session_state.pop("dashboard_force_read", False)  # Refresh never bypasses the shared quota limit.
    data, error = shared_refresh().read(load_dashboard)
    if error:
        st.error(error)
        if data is not None:
            st.warning("Showing the last successful snapshot. It may be out of date.")
    if data is None:
        st.info("No successful Sheets read yet. A read error is not an empty workbook.")
        st.button("Refresh", key="refresh", on_click=request_refresh, help="Check the shared snapshot")
        return
    if getattr(data, "source_counts", {}):
        st.caption("Workbook sources · " + " · ".join(f"{label}: {count} cases" for label, count in data.source_counts.items()))
    complaints, routing = st.tabs(["Complaints", "Routing activity"])
    with complaints:
        render_complaints(data)
    with routing:
        render_routing(data.cases)
    st.caption(f"Last successful data refresh: {data.refreshed_at} · Read-only Google Sheets view")
    st.caption(f"Last recorded activity: {data.last_activity or 'None recorded'} · No worker heartbeat is available.")


dashboard()
