# LangChain Academy source snapshot

`parallelization.py.txt` is the unmodified, MIT-licensed research graph from LangChain Academy, at commit `c91e13b761d58623e331d4019ede9d24157b342d`. The original uses Tavily, Wikipedia and OpenAI. Its license is included with this snapshot. [Upstream source](https://github.com/langchain-ai/langchain-academy/blob/c91e13b761d58623e331d4019ede9d24157b342d/module-4/studio/parallelization.py)

The adjacent offline adaptation retains the upstream `question`, `context` and `answer` state and its fan-out/fan-in graph. It injects retrieval and answer functions so the integration can run in CI without external credentials. The managed path supplies one callable for the bounded research subgraph.
