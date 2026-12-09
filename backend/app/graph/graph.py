"""Wiring for the planning graph.

parse_request -> [research | find_places | climate] -> pick_places -> choose_stay
    -> schedule -> validate --(errors, attempts left)--> pick_places
                            --(errors, none left)-----> drop_and_continue -> add_routes
                            --(passes)----------------> add_routes
add_routes -> write -> END
"""

from langgraph.graph import END, START, StateGraph

from app.graph import guards
from app.graph.deps import GraphDeps
from app.graph.nodes import MAX_PICK_ATTEMPTS, Nodes
from app.graph.state import TripState, UserRequest
from app.planning.validator import has_errors

RECURSION_LIMIT = 40  # a full run with two retries is about 20 steps


def route_after_parse(state: TripState):
    if state.status != "running":
        return END
    return ["research", "find_places", "climate"]


def route_after_validate(state: TripState) -> str:
    if not has_errors(state.violations):
        return "add_routes"
    can_help = guards.retry_can_help(
        state.violations, state.shortlist, state.dropped, state.request.budget
    )
    if state.attempts < MAX_PICK_ATTEMPTS and can_help:
        return "pick_places"
    return "drop_and_continue"


def build_graph(deps: GraphDeps):
    nodes = Nodes(deps)
    graph = StateGraph(TripState)
    for name in (
        "parse_request",
        "research",
        "find_places",
        "climate",
        "pick_places",
        "choose_stay",
        "schedule",
        "validate",
        "drop_and_continue",
        "add_routes",
        "write",
    ):
        graph.add_node(name, getattr(nodes, name))

    graph.add_edge(START, "parse_request")
    graph.add_conditional_edges(
        "parse_request", route_after_parse, ["research", "find_places", "climate", END]
    )
    # The three branches run in parallel; pick_places waits for all of them.
    graph.add_edge(["research", "find_places", "climate"], "pick_places")
    graph.add_edge("pick_places", "choose_stay")
    graph.add_edge("choose_stay", "schedule")
    graph.add_edge("schedule", "validate")
    graph.add_conditional_edges(
        "validate", route_after_validate, ["pick_places", "drop_and_continue", "add_routes"]
    )
    graph.add_edge("drop_and_continue", "add_routes")
    graph.add_edge("add_routes", "write")
    graph.add_edge("write", END)
    return graph.compile()


async def run_trip(graph, request: UserRequest, day_windows=None) -> TripState:
    state = TripState(request=request, day_windows=day_windows or {})
    result = await graph.ainvoke(state, {"recursion_limit": RECURSION_LIMIT})
    return TripState.model_validate(result)
