# Agentic Trip Planner

A multi-agent trip planner. You describe the trip once, specialist agents propose and push back on each other's choices, and you get a small set of itineraries that fit your budget and priorities, with the trade-offs explained.

> **Status:** Phases 1-4 are built and tested with sample data and a stand-in model. A real run against the Claude API has not been tried yet. The implementation spec is [SPEC.md](SPEC.md).

## What "negotiation" means here

Trip choices conflict: the cheapest flight lands at 2 a.m., the best-located hotel breaks the budget, the activity you want is across town. Each agent argues for one concern, and a coordinator settles the conflicts using your priorities.

Negotiation happens between the agents. The application does not haggle with airlines or hotels, and it never books or pays for anything.

## Agents

| Agent | Job | Argues for |
|---|---|---|
| **Intake** | Turns your free-text request into a structured trip brief and asks about anything missing | An accurate brief |
| **Flight** | Finds round-trip flights | Sensible times, few stops, fair price |
| **Stay** | Finds accommodation | Location, comfort, fair price |
| **Activity** | Builds the day-by-day plan | Your interests, a realistic pace |
| **Budget** | Totals costs and rejects plans that overspend | Your spending limit |
| **Coordinator** | Runs the rounds, resolves conflicts, presents the result | Your priorities overall |

Intake, Flight, Stay and Activity are Claude models. Budget and Coordinator are plain code, not model calls, so totals, checks and rankings come out the same every time.

## How a plan is made

```mermaid
flowchart TD
    U[You] --> I[Intake agent]
    I --> C[Coordinator]
    C --> F[Flight agent]
    C --> S[Stay agent]
    C --> A[Activity agent]
    F --> B[Budget agent]
    S --> B
    A --> B
    B --> D{Conflicts?}
    D -- "yes: counter-proposals" --> C
    D -- no --> O[2 or 3 itineraries]
    O --> R{You approve?}
    R -- "change something" --> C
    R -- yes --> E[Final itinerary]
```

1. **Brief.** Intake collects dates, origin, destination, budget, travellers, must-haves and a ranking of what matters most.
2. **Propose.** Flight, Stay and Activity agents each return ranked options.
3. **Critique.** The Budget agent and the other specialists flag conflicts, such as an arrival after hotel check-in closes.
4. **Counter.** Agents revise their options to resolve the flagged conflicts.
5. **Settle.** The loop stops when no hard constraint is broken, or after 3 rounds.
6. **Decide.** You pick an itinerary or ask for changes.

### Negotiation rules

- **Hard constraints** (budget ceiling, fixed dates, accessibility needs) are never traded away.
- **Soft preferences** (aisle seat, boutique hotel) can be traded, in the order of your ranking.
- Code, not a model, adds up prices and checks hard constraints.
- If the travel data lacks a fact, such as step-free access or check-in hours, the plan shows it as "not checked". It never counts as met.
- If no plan satisfies every hard constraint, the coordinator says which ones collide and asks you which to relax.
- Every compromise is listed in plain language, for example: "Chose a 20-minute-farther hotel to save $180."

## Example

```text
$ trip-planner plan
> 5 days in Lisbon from Boston in May, two adults, $3,000 total.
  We love food and old neighbourhoods. No early flights.

Option A (balanced)   $2,870   evening departure, hotel in Alfama
Option B (cheapest)   $2,410   one stop, guesthouse in Graça
Trade-off in B: 4 extra hours of travel to save $460.
```

The figures above are illustrative, not real prices.

## Where it runs

On your Mac, in a terminal, from the project folder. Only the Claude models run remotely, through the Claude API. Trips, preferences and negotiation history are saved in a local SQLite file, `~/.trip-planner/trips.db`. It needs no server, Docker or Kubernetes. A Docker image would only be added if the app is ever deployed.

## Tech stack

| Area | Choice |
|---|---|
| Language | Python 3.12 |
| Environment and packages | [uv](https://docs.astral.sh/uv/) |
| Models | Claude API through the official `anthropic` SDK, default `claude-opus-5-5` |
| Agent loop | Plain Python orchestration with tool use, no agent framework |
| Messages between agents | Pydantic models, returned as structured outputs |
| Interface | Command line first; web UI with FastAPI in Phase 6 |
| Storage | SQLite (Python standard library) for saved trips, preferences and negotiation history |
| Travel data | Mock JSON files in `data/mock/` first; live providers in Phase 5 |
| Tests | `pytest` |

The model is a setting. Moving the specialist agents to `claude-sonnet-5-5` or `claude-haiku-5-5` would cost less, and should be compared on the same sample trips before switching. See [Anthropic's pricing](https://www.anthropic.com/pricing) for current rates.

## Planned project structure

```text
AgenticTripPlanningApplication/
├── README.md
├── SPEC.md                 # implementation spec
├── pyproject.toml
├── uv.lock
├── src/trip_planner/
│   ├── cli.py              # command-line entry point
│   ├── coordinator.py      # negotiation loop (code)
│   ├── agents/             # intake, flight, stay, activity (Claude); budget (code)
│   ├── prompts/            # one system prompt per agent
│   ├── models.py           # TripBrief, Proposal, Objection, Itinerary
│   ├── constraints.py      # price totals and hard-constraint checks
│   ├── scoring.py          # ranking, option choice, trade-off text
│   ├── llm.py              # Claude API calls and spending limits
│   ├── db.py               # SQLite storage
│   ├── config.py           # settings
│   ├── ids.py              # short IDs
│   ├── data.py             # mock data loader
│   ├── render.py           # terminal output and Markdown export
│   └── tools/              # search tools (mock, then live)
├── data/mock/              # sample flights, stays, activities
└── tests/
```

## Setup

```bash
uv python pin 3.12
uv sync --extra dev

ant auth login        # or: export ANTHROPIC_API_KEY=...

uv run trip-planner plan
```

Sample data covers Boston-Lisbon and New York-Rome, April to June 2027. Run commands from the project folder.

| Command | What it does |
|---|---|
| `plan` | Plan a trip interactively |
| `brief`, `negotiate` | Save a trip, then plan it |
| `trips`, `history` | See saved trips and how options were negotiated |
| `revise`, `choose`, `export` | Change a trip, pick an option, export it as Markdown |
| `prefs` | Save preferences such as your home city |
| `data check` | Validate the sample data |

Running the planner calls the Claude API, which is billed per token. Never commit an API key.

Run the tests with `uv run pytest`. They make no API calls and cost nothing.

## Roadmap

- [x] **Phase 1:** trip brief (Intake agent), data models, mock data, saved trips and preferences
- [x] **Phase 2:** specialist agents with search tools
- [x] **Phase 3:** coordinator, negotiation loop and constraint checks
- [x] **Phase 4:** command-line interface and Markdown itinerary export
- [ ] **Phase 5:** live travel data (search results cached locally), with calendar export
- [ ] **Phase 6:** web UI (FastAPI), and negotiation between several travellers' preferences

## Limitations

- Mock prices are not real. Even with live data, check prices and availability before booking.
- Check visa, health and entry requirements with official sources.
- No booking or payment is performed.
- Round trips to one destination only, by air, with prices in USD.
