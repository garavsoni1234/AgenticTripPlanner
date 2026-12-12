# Agentic Trip Planner

A multi-agent trip planner. You describe the trip once, specialist agents propose and push back on each other's choices, and you get a small set of itineraries that fit your budget and priorities, with the trade-offs explained.

> **Status:** Phases 1-4 are built, plus live flights and hotels (the first part of Phase 5) and a local web interface (the first part of Phase 6). Everything has been tested only with sample data, a stand-in model and canned search results. One sample-data trip has been planned for real through a Claude Pro sign-in (see [Setup](#setup)). No run has been made against the Claude API or the real SerpApi service. The implementation spec is [SPEC.md](SPEC.md). Instructions for working on this project with Claude Code are in [CLAUDE.md](CLAUDE.md).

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

On your Mac, in a terminal, from the project folder. Only the Claude models (through your Claude Code sign-in or the Claude API) and, if you set a SerpApi key, the flight and hotel searches run remotely. Trips, preferences and negotiation history are saved in a local SQLite file, `~/.trip-planner/trips.db`. It needs no server, Docker or Kubernetes. A Docker image would only be added if the app is ever deployed.

## Tech stack

| Area | Choice |
|---|---|
| Language | Python 3.12 |
| Environment and packages | [uv](https://docs.astral.sh/uv/) |
| Models | Claude Code with your own plan (default `claude-sonnet-5-5`), or the Claude API through the `anthropic` SDK (default `claude-opus-5-5`) |
| Agent loop | Plain Python orchestration with tool use, no agent framework |
| Messages between agents | Pydantic models, returned as structured outputs |
| Interface | Command line, and a local web page (FastAPI) started with `trip-planner serve` |
| Storage | SQLite (Python standard library) for saved trips, preferences, negotiation history and cached live searches |
| Travel data | Live flights and hotels through SerpApi; sample JSON files in `data/mock/` otherwise |
| Tests | `pytest` |

The model is a setting. Moving the specialist agents to `claude-sonnet-5-5` or `claude-haiku-5-5` would cost less, and should be compared on the same sample trips before switching. See [Anthropic's pricing](https://www.anthropic.com/pricing) for current rates.

## Project structure

```text
AgenticTripPlanningApplication/
├── README.md
├── SPEC.md                 # implementation spec
├── CLAUDE.md               # instructions for Claude Code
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
│   ├── claude_code.py      # Same agents, run through your Claude Code sign-in
│   ├── db.py               # SQLite storage
│   ├── config.py           # settings
│   ├── ids.py              # short IDs
│   ├── data.py             # mock data loader
│   ├── render.py           # terminal output and Markdown export
│   ├── plain.py            # option IDs and cents in agent text become names and dollars
│   ├── web.py              # local web interface (FastAPI)
│   ├── static/index.html   # the web page
│   ├── live.py             # live flights and hotels through SerpApi
│   └── tools/              # search tools over the loaded travel data
├── data/mock/              # sample flights, stays, activities
├── data/world_places.json  # cities available with live data
└── tests/
```

## Setup

```bash
uv python pin 3.12
uv sync --extra dev

claude auth login     # sign in with your Claude plan, once

uv run trip-planner plan
```

### Which account pays

| Backend | When it is used | Cost |
|---|---|---|
| Claude Code | By default, if Claude Code is installed | Counts against your Claude plan's usage limits; no extra charge |
| Claude API | If Claude Code is not installed, or `backend = "api"` | Billed per token; needs `ant auth login` or `ANTHROPIC_API_KEY` |

Choose one in `trip-planner.toml`:

```toml
[api]
backend = "claude_code"   # "auto" (default), "api" or "claude_code"
```

With Claude Code:

- It is for your own personal use. Anthropic does not allow routing other people's requests through your plan, so anyone else running this app needs their own sign-in, and a hosted version needs an API key.
- API keys are removed before Claude Code is started, so a run cannot be billed to the API by accident.
- The app runs the searches itself and sends the results with each request, because Claude Code cannot call its search functions.
- The app finds `claude` on your PATH or inside the VS Code extension. Set `CLAUDE_BIN` if it is somewhere else. If you have no `claude` command for `claude auth login`, signing in through the VS Code extension is enough.
- The one run so far made 13 model calls, about 69,000 input and 13,500 output tokens.
- `max_cost_usd_per_run` does not apply; the limit of 40 calls per run still does.

Sample data covers Boston-Lisbon and New York-Rome, April to June 2027. Run commands from the project folder.

### Live flights and hotels

Create a [SerpApi](https://serpapi.com) account and set its key. The planner then searches Google Flights and Google Hotels for your dates:

```bash
export SERPAPI_API_KEY=...
uv run trip-planner plan
```

- Without the key, the planner uses sample data and says so.
- Each planning run makes 3 searches (two flight searches, one hotel search). The same search repeated within 15 minutes (flights) or 60 minutes (hotels) is answered from the local cache.
- Only the 110 cities in `data/world_places.json` are supported (add more by copying an entry: code, city, country, airports, coordinates and a rough daily spend). A trip saved for one of them needs the key every time it is planned again.
- Activities and daily spending are still sample estimates. Sample activities exist mainly for Lisbon and Rome, with a few in New York and Boston. Elsewhere, plans have no activities.
- Hotel listings give no check-in closing time, so late arrivals show as "not checked". They don't report step-free access either, so a step-free requirement rules out every live hotel.
- A hotel's distance to the centre is estimated from map coordinates, and its type is guessed from its name.
- Hotel prices assume two people to a room, and the hotel search assumes you arrive the day after you leave. Flights are priced as two one-way fares.

| Command | What it does |
|---|---|
| `plan` | Plan a trip interactively |
| `brief`, `negotiate` | Save a trip, then plan it |
| `trips`, `history` | See saved trips and how options were negotiated |
| `revise`, `choose`, `export` | Change a trip, pick an option, export it as Markdown |
| `prefs` | Save preferences such as your home city |
| `serve` | Open the web interface at http://127.0.0.1:8000 |
| `data check` | Validate the sample data |

Planning uses your Claude plan or the Claude API (see above). With a SerpApi key, each run also uses SerpApi searches from your plan. Never commit an API key.

### Web interface

```bash
uv run trip-planner serve          # then open http://127.0.0.1:8000
```

Four screens: describe the trip, answer the planner's questions and check the brief, watch the agents negotiate live, then compare options, choose one and export it as Markdown. Saved trips are listed on the first screen. It uses the same code, database and sign-in as the command line.

- It listens on this computer only. The address is fixed to `127.0.0.1`, other host names are refused, and requests from other websites' pages are refused. This keeps it within the personal-use terms for the Claude Code backend. Do not put it behind a tunnel or reverse proxy for other people.
- One plan runs at a time. The page keeps working if you close the tab; open the trip again from the saved list.
- Change the port with `--port`.

Run the tests with `uv run pytest`. They make no API calls and cost nothing.

## Roadmap

- [x] **Phase 1:** trip brief (Intake agent), data models, mock data, saved trips and preferences
- [x] **Phase 2:** specialist agents with search tools
- [x] **Phase 3:** coordinator, negotiation loop and constraint checks
- [x] **Phase 4:** command-line interface and Markdown itinerary export
- [ ] **Phase 5:** live travel data (flights and hotels done; live activities and calendar export to do)
- [ ] **Phase 6:** local web UI (FastAPI) done; negotiation between several travellers' preferences to do

## Limitations

- Sample prices are not real. Even with live data, check prices and availability before booking.
- Check visa, health and entry requirements with official sources.
- No booking or payment is performed.
- Round trips to one destination only, by air, with prices in USD.
