# I built MCS so AI agents can follow a trail of memories

[MCS](https://github.com/Dhyana-c/MCS) (Maximum-Context Subgraph) is an open-source long-term memory engine for AI agents. It organizes entities, facts and events from documents into a persistent knowledge graph. An agent can follow relationships through the graph and check what the original sources actually say.

**I want agents to draw on far more knowledge than they can read in a single context window.**

Loading the entire archive eventually fills the window. Retrieving a handful of passages up front can miss a crucial connection. Sometimes the agent only learns what to look for next after reading the first document.

MCS puts the model in charge of a retrieval loop. **Every piece of evidence can change where the agent looks next.** I ran it on all 2,556 MultiHop-RAG questions. Across the 2,255 answerable questions, the excerpts it read reached **94.81% Hits@10**.

## What can agents borrow from human memory?

You’ve forgotten a former colleague’s name. Someone says, “You two stayed up all night shipping the first release.” Suddenly you remember.

That detail is a **retrieval cue**. In a [classic experiment](https://doi.org/10.1016/S0022-5371(66)80048-8), Endel Tulving and Zena Pearlstone found that people recalled more words from a list when given category names. That raises an intriguing design question for agents. **What if the agent could go looking for its own retrieval cues?**

![A cognitive analogy for MCS showing persistent knowledge, working context and the current focus of attention](memory-en.png)

Nelson Cowan’s [model of working memory](https://www.cambridge.org/core/books/abs/models-of-working-memory/an-embeddedprocesses-model-of-working-memory/A16A927D2D70A98FD61D13A3A935313D) offers a useful analogy. The graph serves as long-term memory. The current context acts like working memory. One question takes the spotlight at a time.

MCS implements that idea outside the model, in the code that assembles each request. The agent can shift focus, leave a note, set details aside and recover the original text by reference. **A single clue can bring a document from years ago back into view.**

## When the first document changes the search

Alice works in Marketing. Her official position is in R&D. Ask an agent which department she belongs to and the newest document in the archive gives it only half the story.

The clue is a short phrase in the transfer notice. Alice kept her original position. To find out where that position sits, the agent needs to go back to an older HR record. Ask who leads the Platform Group under R&D and it needs a third document.

![The offline demo cites separate records for Alice’s assignment, her official position and the team lead](demo-en.png)

*This screenshot comes from the scripted offline demo. You can inspect the records, graph and tool calls without a model key.*

## What happens to the evidence when the agent shifts focus?

![An example search follows a clue in the transfer notice back to Alice’s HR record](loop-en.png)

With a live model, the agent can search for Alice, follow her employment relationship and read the original HR file. When the question shifts to the team lead, the agent can set the transfer notice aside. It can restore that record later to check a citation.

**Forgetting here means taking a record out of the current context.** The original text and its links remain in SQLite.

The graph gives the relationship itself a place to store evidence. In a path like *Alice ↔ holds a position in ↔ R&D*, the middle fact has a source. The dated transfer lives in a separate event store and stays out of graph compression. If a one-hop neighborhood is too large for a single request, the agent can retrieve it in groups of whole records. MCS checks the request budget before each call. An oversized individual record or an exhausted cumulative budget can still end a query early.

## Finding one clue and finding the whole story

I built a graph from 609 articles and ran all 2,556 MultiHop-RAG questions. The official retrieval script scores the 2,255 answerable questions.

![Excerpt and stored-chunk Hits@10 were 94.81% and 93.04%. Micro-averaged evidence recall was 64.38% and 60.49%.](scores-en.png)

**For 2,138 questions, the first ten excerpts contained at least one gold evidence sentence. For 871, they contained every gold sentence.** That gap is what interests me. In Alice’s case, retrieving the transfer notice alone could count as a hit while leaving her official department unresolved.

Both series come from the same queries. Excerpts can cross chunk boundaries. The second series counts distinct stored chunks that overlap those excerpts, so it can include text the agent never saw. The first three metrics come from the official evaluator. Micro-averaged evidence recall is an additional measure. Answer correctness needs a separate evaluation.

I used DeepSeek-V4.1-Flash-1017 with thinking disabled and a local BGE-M3 embedding service. The [V3 English evaluation profile](https://github.com/Dhyana-c/MCS/blob/main/bench/multihop_rag/profiles/english_v3.json) adds a cross-source verification instruction to the default behavior. The full run reuses 300 development questions. On the remaining 1,975 answerable questions, Hits@10 was 94.48% for excerpts and 92.56% for stored chunks.

A bounded window still leaves room for an expensive search. With an estimated 50K window per request, usage across calls averaged **87,115 tokens per question**. Median latency was **41.78 seconds** at concurrency 16. I want to reduce repeated context and help the agent stop when further searches yield no new evidence. [Read the full report and reproduction steps](https://github.com/Dhyana-c/MCS/blob/main/bench/multihop_rag/reports/full_v3_20261220.md).

## Try the two sample questions

Run these commands in a Python 3.10+ virtual environment.

~~~bash
python -m pip install "mcs-core[agent]==0.2.1"
mcs serve --demo
~~~

Open the [local demo](http://127.0.0.1:8000). Click **Try multi-hop question**, then **Try unanswerable question**. The second asks when Bob joined the company and how much he earns. See if you can find either detail in the three source records.

The released demo needs no API key. Importing your own documents and asking free-form questions requires a model connection and can incur charges. Keep the unauthenticated server on localhost. For the latest query changes, follow the [source installation instructions on main](https://github.com/Dhyana-c/MCS#five-minute-quickstart).

MCS uses Python and SQLite and is available under the MIT license. If you work on persistent agent memory, I’d love to see a [small, anonymized example](https://github.com/Dhyana-c/MCS/issues) where an agent found the right first document and missed the clue that should have sent it to the next one.
