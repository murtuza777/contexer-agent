# Milestone I: spending less on models, 2026-11-30

The plan for making a run cost less without making it worse, for Contexer's
own agents and for the coding agent it drives. Tickets are in
[tickets.md](tickets.md) under "Milestone I". This page says what was read,
what the code already does, what is missing, and in what order it is built.

The goal behind it is in [roadmap.md](roadmap.md) §1: a person with a small
or open model should get work that otherwise needs a large one. That is
only true if the harness itself is cheap to run.

## 1. What was read

| Source | What it shows |
| --- | --- |
| [Don't Break the Cache](https://arxiv.org/abs/2601.06007) (Lumer et al., 2026) | Over 500 agent sessions on three providers, prompt caching cut cost by 41 to 80% and time to first token by 13 to 31%. Keeping what changes out of the cached part did better than caching everything. |
| [Context Engineering for AI Agents](https://manus.im/blog/Context-Engineering-for-AI-Agents-Lessons-from-Building-Manus) (Manus, 2025) | An agent reads about 100 tokens for each one it writes, so the input price decides the bill. Keep the start of the prompt identical, only append to the conversation, never add or remove tools in the middle of a task, keep failed actions in view. |
| [Effective context engineering for AI agents](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents) (Anthropic, 2025) | Clear old tool results, keep notes outside the conversation, load data when it is needed, keep tools few and their results small. |
| [Prompt caching with Azure OpenAI](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/prompt-caching) (Microsoft, 2026) | Caching is automatic from 1,024 identical leading tokens, covers messages and tool definitions, and is reported as `cached_tokens`. Before GPT-5.6 a `prompt_cache_key` routes related requests to the same cache; above about 15 requests a minute on one key some miss. |
| [Separating code reasoning and editing](https://aider.chat/2024/09/26/architect.html) (Aider, 2024) | A strong model that plans with a cheap model that edits scored 85%, the same as two costly models. |
| [FrugalGPT](https://arxiv.org/abs/2305.05176), [RouteLLM](https://www.lmsys.org/blog/2024-07-01-routellm/) | Asking a cheap model first and a strong one only when the cheap answer is not good enough keeps most of the quality for a fraction of the cost. Both need a way to judge the cheap answer. |
| Measurements of Playwright MCP ([one](https://scrolltest.medium.com/playwright-mcp-burns-114k-tokens-per-test-the-new-cli-uses-27k-heres-when-to-use-each-65dabeaac7a0), [two](https://itnext.io/why-does-playwright-mcp-use-so-many-tokens-da56b6dbd2db)) | A browser agent's cost is mostly old page snapshots that stay in the conversation: 114,000 tokens for one sign-in test. |

Two of these pull against each other. Clearing old results makes the prompt
smaller, and it also changes an earlier message, which voids the provider's
cache from that message on. A model with caching is cheapest when the
conversation is left alone; a model without it is cheapest when the
conversation is short. `CTX-6` is about that.

## 2. What Contexer already does

Read from the code on 2026-11-30 (`src/contexer/`).

| Practice | State |
| --- | --- |
| A stable start of the prompt | Done. No prompt holds a time, a run id or per-step state; what changes per run is in the first user message; tools are bound once in a fixed order (`crew/base.py`, `browser/tools.py`). |
| Small tool results | Done. A page snapshot is at most 4,000 characters, any tool result at most 20,000, a screenshot is saved and never sent (`observer/playwright.py`, `crew/base.py`). |
| Old results cleared | Done at 60% of the model's window (`crew/base.py: _drop_old_results`, `CTX-3`). How often it then rewrites the conversation is not known (`CTX-6`). |
| Cache markers | Anthropic only (`llm/chat.py`). OpenAI and Azure got no `prompt_cache_key` and nothing was measured live (`COST-2`); both since done (`COST-6`, `COST-7`). |
| Cached tokens counted | In the transcript and the trace, and priced when the model's record has a cached price. Not in `run.json`; the project's rate pair has no cached rate; a cache write is priced as input. |
| A model per agent | Done (`[agents.<name>]`, `MOD-5`). No setting for how hard a model thinks. |
| A stronger model only when needed | Not built. The coding agent has one model for the whole run. |
| A planner apart from the coder | Done (`BRIEF-1`). Not measured with a cheap coder (`BRIEF-2`, `EVAL-2`). |
| The coding agent keeps its session | Done: a repair resumes the session unless it repeated itself or was undone (`graph/nodes.py`). |
| Work skipped when nothing changed | `contexer test --again` replays with no model. `contexer test` always runs the Intent agent. |

## 3. What is built, in order

| Order | Ticket | What changes | Why this place |
| --- | --- | --- | --- |
| 1 | `COST-5` | Cached tokens and the model's name in `run.json`; the cached share in `runs --stats` | Nothing else can be judged without it |
| 2 | `COST-6` | A cache key on OpenAI and Azure; a cached rate beside the rate pair; cache writes priced | The largest saving the sources measured, and a small change |
| 3 | `CTX-6` | Old results are cleared in one step, down to a lower mark, and each clearing is recorded | Keeps `COST-6` from being undone at every step |
| 4 | `MOD-6` | `effort` per agent | The cheapest lever after caching: the same model and cache, fewer tokens |
| 5 | `COST-7` | One live measurement on Azure: cached share and tokens per agent | Closes the open line of `COST-2` and decides `COST-8` |
| 6 | `MOD-7` | A second, stronger coding model for the checks the first could not pass | The lever the goal depends on; the proof rule already says when the cheap model failed |
| 7 | `EVAL-4` | A fixed benchmark sample; cost and tokens in every comparison | Makes `EVAL-1` and `EVAL-2` affordable to repeat |
| 8 | `COST-8` | The Intent result reused when nothing changed | Built only if `COST-7` shows the Intent agent takes a tenth of a run or more |
| later | `MOD-8` | A recommended model for each agent | Needs `EVAL-1`, which needs the owner's deployments |

Each ticket: tests first and seen failing, then the change, lint, type
checks and the full suite in CI, then one pull request.

### State, 2026-11-30

| Ticket | State |
| --- | --- |
| `COST-5`, `COST-6`, `CTX-6`, `MOD-6`, `MOD-7`, `EVAL-4` | Built, each with what is still open in [tickets.md](tickets.md) |
| `COST-7` | Done: 92% and 93% of a run's input read from the cache on Azure `gpt-5.4` ([results](../../bench/RESULTS.md)) |
| `COST-8` | Closed without building: the Intent agent is 2% of a run |
| `MOD-8` | Waits for `EVAL-1`, which waits for the small and open models to be deployed |

What the measurement changed in the plan: the saving from the cache is
already there for a model that has one, so the next gain is not in
Contexer's own agents on such a model. It is in the coding agent's model
(`MOD-7`, to be measured by `EVAL-2`) and in models with no cache, where
nothing here has been measured yet.

## 4. What this does not do

- **No model answers are cached by meaning.** A stored answer returned for a
  similar question is wrong too often for a tool whose claim is proof.
- **No batch interface.** Half price for a day's wait suits offline jobs; an
  agent's next step needs the last one's answer.
- **No router that guesses difficulty.** `MOD-7` escalates on a failed check,
  which code observes. Nothing predicts.
- **No claim of a saving before `COST-7` and `EVAL-2` have measured one.**

## 5. Limits on spending while building this

- Live runs use the owner's Azure deployment only, and each live step states
  its cost before it runs.
- `COST-7` is one Tester run and one repeat of it: under $2.
- A benchmark is run on a sample first (`EVAL-4`), never the full suite
  without saying what it will cost.
