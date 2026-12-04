"""Local read-only Bank LLC dashboard. Launch with: streamlit run app.py"""

import time

import streamlit as st

from complaint_router.dashboard import (
    DashboardReadError, STATUSES, filter_cases, load_dashboard, redact_addresses,
)
from complaint_router.routing_policy import TEAMS

st.set_page_config(page_title="Bank LLC · Complaint desk", page_icon="🏦", layout="wide")
st.title("Bank LLC · Complaint desk")
st.caption("Read-only · Saved Google Sheets data · No agents, model calls, writes, or email sends")


def safe_rows(rows, columns):
    return [{name: redact_addresses(row.get(name, "")) for name in columns} for row in rows]


@st.fragment(run_every=15)
def dashboard():
    manual = st.button("Refresh", help="Read the workbook again; never runs the worker")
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
        return
    st.caption(f"Last successful data refresh: {data.refreshed_at}")
    st.caption(f"Last recorded activity: {data.last_activity or 'None recorded'} · No persisted worker heartbeat is available.")
    if data.missing_assignments:
        st.info("Assignments has not been created yet. No saved delivery history is available.")
    st.subheader("Overview")
    for column, (label, value) in zip(st.columns(4), data.metrics.items()):
        column.metric(label, value)
    for column, (team, count) in zip(st.columns(3), data.team_counts.items()):
        column.metric(team, count)
    st.caption("Confirmed assignment counts are unique case IDs, using each case's latest confirmed team. Earlier delivery stays counted while a follow-up is pending.")
    st.subheader("Team queue")
    controls = st.columns([1, 1, 2])
    team = controls[0].selectbox("Team", ["All teams", *TEAMS.values(), "Unassigned"])
    status = controls[1].selectbox("Routing status", ["All statuses", *STATUSES])
    search = controls[2].text_input("Case-ID search", placeholder="CASE-…")
    cases = filter_cases(data.cases, team, status, search)
    columns = ["Case ID", "Product", "Issue", "Summary", "Team", "Latest activity", "Status", "Reason"]
    if cases:
        st.dataframe(safe_rows(cases, columns), hide_index=True, width="stretch")
    else:
        st.info("No cases match these filters." if data.cases else "The saved workbook contains no cases yet.")
        return
    selected = st.selectbox("Select a case", [case["Case ID"] for case in cases])
    case = next(case for case in cases if case["Case ID"] == selected)
    st.subheader("Case detail")
    st.text(selected)
    st.text(f"{case['Status']} · {redact_addresses(case['Reason'])}")
    st.markdown("**Agent 2 summary**")
    st.text(redact_addresses(case["Summary"]) or "Not classified yet.")
    st.markdown("**Supporting evidence**")
    st.text(redact_addresses(case["Evidence"]) or "No evidence saved yet.")
    st.caption("Evidence Gmail message ID: " + (case["Evidence Message ID"] or "Not recorded"))
    if case["Status"] == "Awaiting classification" and case["Summary"]:
        st.info("This is the earlier saved classification. A newer linked email still awaits classification.")
    st.markdown(f"**Linked emails · {len(case['emails'])} messages → one case ID**")
    st.dataframe(safe_rows(case["emails"], ["Gmail Message ID", "Received Time", "Subject", "Intake Decision"]),
                 hide_index=True, width="stretch")
    st.markdown("**Team assignment history**")
    if case["assignments"]:
        st.dataframe(safe_rows(case["assignments"], ["Team", "Delivery Status", "Sent Time", "Gmail Sent-Message ID",
                      "Classified Message IDs", "Reason"]), hide_index=True, width="stretch")
    else:
        st.info("No saved assignment attempts for this case.")


dashboard()
