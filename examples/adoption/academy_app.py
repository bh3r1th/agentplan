"""Offline-capable adaptation of the MIT-licensed LangChain Academy research graph.

See upstream/ for the pinned original and its license. This module is independent
of AgentPlan and can run with application-supplied search and answer backends.
"""

import operator
from collections.abc import Callable, Sequence
from typing import Annotated

from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

ANSWER_TEMPLATE = "Answer the question {question} using this context: {context}"


class State(TypedDict, total=False):
    question: str
    answer: str
    context: Annotated[list[str], operator.add]


def build_graph(
    web: Callable[[str], str],
    wikipedia: Callable[[str], str],
    answer: Callable[[str, Sequence[str]], str],
    managed: Callable[[State], State] | None = None,
):
    builder = StateGraph(State)
    if managed is not None:
        builder.add_node("research", managed)
        builder.add_edge(START, "research")
        builder.add_edge("research", END)
    else:

        def search_web(state: State) -> State:
            return {"context": [web(state["question"])]}

        def search_wikipedia(state: State) -> State:
            return {"context": [wikipedia(state["question"])]}

        def generate_answer(state: State) -> State:
            return {"answer": answer(state["question"], state["context"])}

        builder.add_node("search_web", search_web)
        builder.add_node("search_wikipedia", search_wikipedia)
        builder.add_node("generate_answer", generate_answer)
        builder.add_edge(START, "search_web")
        builder.add_edge(START, "search_wikipedia")
        builder.add_edge(["search_web", "search_wikipedia"], "generate_answer")
        builder.add_edge("generate_answer", END)
    return builder.compile()
