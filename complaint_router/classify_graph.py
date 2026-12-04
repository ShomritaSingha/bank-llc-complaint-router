"""LangGraph handoff: persisted intake event -> eligibility -> shared Agent 2."""

from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from complaint_router.classify import classify_case, ensure_classification_columns
from complaint_router.sheets_store import LOG


class HandoffState(TypedDict, total=False):
    message_id: str
    case_id: str
    decision: str
    eligible: bool
    result: str


def build_handoff(store, get_provider):
    def saved_intake(state):
        _, data = store.snapshot()
        eligible = state["decision"] in ("NEW_COMPLAINT", "FOLLOW_UP") and bool(state["case_id"])
        eligible = eligible and any(
            row[0] == state["message_id"] and row[6] == state["decision"] and row[8] == state["case_id"]
            for row in data[LOG][1:]
        )
        return {"eligible": bool(eligible), "result": "ineligible"}

    def agent_2(state):
        ensure_classification_columns(store)
        return {"result": classify_case(store, state["case_id"], get_provider)}

    graph = StateGraph(HandoffState)
    graph.add_node("saved_intake", saved_intake)
    graph.add_node("agent_2", agent_2)
    graph.add_edge(START, "saved_intake")
    graph.add_conditional_edges("saved_intake", lambda state: "agent_2" if state["eligible"] else END)
    graph.add_edge("agent_2", END)
    return graph.compile()
