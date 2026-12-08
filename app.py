"""Local, read-only ResolveAI dashboard for Bank LLC's saved Sheets records."""

from html import escape
import time

import streamlit as st

from complaint_router.dashboard import (
    DashboardReadError, STATUSES, category_counts, complaint_category, complaint_subject,
    filter_cases, filter_complaints, load_dashboard, redact_addresses,
    EASTERN, filter_case_scope, parsed_time, recent_activity, routing_label, status_counts, time_to_route,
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
.page-description { color:#607569; margin: 2px 0 24px; font-size:15px; }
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
[class*="st-key-stat_"]:focus-within { outline:3px solid #87a88a; border-radius:14px; }
.st-key-complaints_panel, .st-key-case_detail { background:white; border:1px solid #d7e2d7;
  border-radius:14px; padding:23px; margin-top:20px; }
.complaint-table { width:100%; border-collapse:collapse; font-size:14px; table-layout:fixed; margin-top:14px; }
.complaint-table th { text-align:left; color:#647669; background:#f5f8f3; padding:13px 12px;
  border-bottom:1px solid #dfe7dd; font-size:12px; font-weight:650; }
.complaint-table td { padding:16px 12px; border-bottom:1px solid #edf1eb; color:#304c3b; overflow-wrap:anywhere; }
.complaint-table th:first-child { width:36%; } .complaint-table th:last-child { width:22%; }
.case-reference { font-family:ui-monospace,monospace; font-size:12px; }
.badge { display:inline-block; padding:5px 12px; border-radius:20px; font-size:12px; font-weight:650; white-space:nowrap; }
.badge.credit { background:#e7efdf; color:#476138; } .badge.loan { background:#f7eedc; color:#8c682e; }
.badge.banking { background:#e1edf0; color:#3c6875; } .badge.other { background:#ecefea; color:#667265; }
.table-count { color:#778679; font-size:12px; padding-top:13px; }
.status-strip { display:flex; flex-wrap:wrap; gap:18px; margin:22px 0 4px; color:#42614c; font-size:12px; }
.status-group { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
.status-group strong { margin-right:4px; }
.status-count { background:#e0eadd; border:1px solid #d0dfcd; border-radius:18px; padding:5px 10px; }
.badge.routed { background:#dcebdd; color:#2d693d; } .badge.pending { background:#fbefda; color:#8b662b; }
.complaint-table th:first-child { width:30%; } .complaint-table th:last-child { width:21%; }
.st-key-activity_feed button { text-align:left; justify-content:flex-start; height:auto; min-height:62px; }
.complaint-table td:last-child .badge { white-space:normal; }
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
            plot = alt.Chart(alt.Data(values=values)).mark_bar(color="#507957", cornerRadiusEnd=3).encode(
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


def render_table(cases, total):
    rows = []
    for case in cases:
        category = complaint_category(case)
        badge = {"Credit Card": "credit", "Loan": "loan", "Banking": "banking"}.get(category, "other")
        rows.append(f'<tr><td class="case-reference">{text(case["Case ID"])}</td><td>{text(complaint_subject(case))}</td><td>{text(case.get("Source", "Live"))}</td>'
                    f'<td><span class="badge {badge}">{text(category)}</span></td>'
                    f'<td><span class="badge {"routed" if routing_label(case) == "Routed" else "pending"}" title="{text(case["Reason"])}">{text(routing_label(case))}</span></td></tr>')
    st.markdown('<table class="complaint-table"><thead><tr><th>Case ID</th><th>Email subject</th><th>Source</th><th>Classification</th><th>Routing status</th></tr></thead>'
                '<tbody>' + ''.join(rows) + '</tbody></table>'
                f'<div class="table-count">Showing {len(cases)} of {total} complaints</div>', unsafe_allow_html=True)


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
    dates_column, case_status_column = st.columns([2, 1])
    dates = dates_column.date_input("Original complaint date · Eastern", value=(), format="MM/DD/YYYY", key="complaint_dates")
    case_status = case_status_column.selectbox("Case status", ["All", "Open", "Resolved"], key="case_status_filter")
    start = dates[0] if dates else None
    end = dates[-1] if dates else None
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
            st.button("Refresh", key="refresh", on_click=request_refresh, help="Read saved Sheets data only")
        search = st.text_input("Search complaints", placeholder="Search by case ID or email subject…", key="complaint_search")
        category = st.selectbox("Category", ["All", "Credit Card", "Loan", "Banking"], key="complaint_category")
        cases = filter_complaints(scoped, category, search)
        render_table(cases, counts["All"])
        render_activity_and_chart(cases)
        options = [case["Case ID"] for case in cases]
        if st.session_state.get("selected_case") not in options:
            st.session_state.selected_case = None
        selected = st.selectbox("Open case detail", options, index=None, placeholder="Select a case to view its emails and routing…", key="selected_case")
    if selected:
        case = next(case for case in cases if case["Case ID"] == selected)
        with st.container(key="case_detail"):
            st.subheader("Case detail")
            st.text(case["Case ID"])
            st.text(f"Classification: {complaint_category(case)} · Receiving team: {case['Team']}")
            st.text(f"Case status: {case['Case status']}")
            if routing_label(case) == "Update pending":
                st.info("Update pending: a newer follow-up is waiting. Earlier confirmed delivery remains in history.")
            st.text(f"Routing status: {case['Status']} · {redact_addresses(case['Reason'])}")
            confirmed = case["confirmed"][-1] if case["confirmed"] else None
            st.caption("Latest confirmed send time: " + (confirmed.get("Sent Time") or "Not recorded") if confirmed else "No confirmed team delivery yet.")
            st.markdown("**Agent 2 summary**")
            st.text(redact_addresses(case["Summary"]) or "Not classified yet.")
            st.markdown("**Supporting evidence**")
            st.text(redact_addresses(case["Evidence"]) or "No evidence saved yet.")
            st.caption("Evidence Gmail message ID: " + (case["Evidence Message ID"] or "Not recorded"))
            if case["Status"] == "Awaiting classification" and case["Summary"]:
                st.info("The saved summary predates a newer linked email awaiting classification.")
            st.markdown(f"**Linked emails · {len(case['emails'])} messages → one case ID**")
            st.dataframe(safe_rows(case["emails"], ["Gmail Message ID", "Received Time", "Subject", "Intake Decision"]), hide_index=True, width="stretch")
            st.markdown("**Team assignment history**")
            if case["assignments"]:
                st.dataframe(safe_rows(case["assignments"], ["Team", "Delivery Status", "Sent Time", "Gmail Sent-Message ID", "Classified Message IDs", "Reason"]), hide_index=True, width="stretch")
            else:
                st.info("No saved assignment attempts for this case.")
    with st.expander("Team routing overview"):
        st.caption("Workbook totals below; the case queue respects the date and case-status filters.")
        for column, (label, value) in zip(st.columns(4), data.metrics.items()):
            column.metric(label, value)
        for column, (team, count) in zip(st.columns(3), data.team_counts.items()):
            column.metric(team, count)
        team = st.selectbox("Team", ["All teams", *TEAMS.values(), "Unassigned"], key="routing_team")
        status = st.selectbox("Routing status", ["All statuses", *STATUSES], key="routing_status")
        queue = filter_cases(scoped, team, status)
        st.dataframe(safe_rows(queue, ["Case ID", "Product", "Issue", "Summary", "Team", "Latest activity", "Status", "Reason"]), hide_index=True, width="stretch")
        st.caption("Confirmed assignment counts use unique case IDs, not update-email counts.")
    st.caption(f"Last successful data refresh: {data.refreshed_at} · Read-only Google Sheets view")
    st.caption(f"Last recorded activity: {data.last_activity or 'None recorded'} · No worker heartbeat is available.")


dashboard()
