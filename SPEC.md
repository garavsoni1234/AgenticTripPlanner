# Agentic Trip Planner: Implementation Spec

Version 1.5, 2026-12-12. `README.md` summarises this spec for users. This version describes the code on branch `version-1.1`.

## 0. How to use this spec

- This spec was planned by **Claude Opus 5.5** (`claude-opus-5-5`). It is to be implemented ("applied") by **Claude Sonnet 5.5** (`claude-sonnet-5-5`) in a separate Claude Code session that has no memory of the planning session. Start that session with Sonnet 5.5 selected (for example `claude --model claude-sonnet-5-5`, or `/model`), then ask it to implement one phase at a time: "Read SPEC.md and implement Phase 1."
- That split is the **development workflow** only. It does not change the models the application calls at runtime: those stay as in the README (default `claude-opus-5-5`, configurable per agent, §11).
- Implementer rules:
  1. Do tasks in the order of §15. Finish a phase, with all of its acceptance criteria passing, before starting the next.
  2. Use uv for the environment and all commands (`uv add` for dependencies, `uv run` to run anything; no manual `pip` or `venv`). Wherever this spec writes `trip-planner` or `pytest`, run it as `uv run ...`. Run `pytest` after each task. No test may call the Claude API unless it is marked `live` (§14).
  3. Do not change a decision in this spec. Where it is silent, pick the simplest option that fits it and append one line to §17 (Implementation notes) saying what you chose.
  4. `README.md` is the user-facing summary of this spec (§1.1). Update it in the same task only if the task changes something it describes: commands, setup, project structure or scope.

## 1. Scope

The command-line trip planner from the README. Built: Phases 1-4 with sample data, and Phase 5 part 1, live flights and hotels through SerpApi (§9.1). Phase 6 part 1, a local web interface (§10.2), is built. Phase 5 part 2 and Phase 6 part 2 are outlined only (§16). Status: 123 tests pass and the `live` test is skipped. Tests use `FakeLLM`, a stand-in `claude` program and canned SerpApi responses. One sample-data trip has been planned through the Claude Code backend (§10.1); no run has been made against the Claude API or SerpApi.

A trip is one round trip: one origin, one destination, fixed outbound and return dates, 1-9 travellers, one budget in USD.

The app runs locally: a command-line program started from the project folder in the user's terminal on macOS (`uv run trip-planner ...`). Only the Claude models (Claude Code or Claude API, §10) and, when live data is on, SerpApi are remote. Storage is a local SQLite file (§8).

### 1.1 Relationship to the README

The README was brought in line with this spec on 2026-12-10. It covers SQLite storage and its location, Budget and Coordinator as code only, flights only with round trips in USD, Phase 1 contents, the project structure, where the app runs, and the test command. The README summarises; where the two differ, this spec decides. SQLite (stdlib `sqlite3`) holds saved trips, preferences, negotiation history and a cache of live search results with expiry (§8). Sample travel data stays as JSON files in `data/mock/`. The city list for live data is `data/world_places.json` (§9.1). Phase 1 also includes the Intake agent, the LLM client wrapper, config, and saved trips and preferences.

### 1.2 Non-goals

Booking, payment, or holding inventory. Real prices for activities and daily spending (only flights and hotels are live). Multi-city, one-way or open-jaw trips. Trains, buses, car hire, airport transfers. Currency conversion (everything is USD). Seat selection and fare classes (economy only). Visa, health or entry checks. User accounts, authentication or multiple local users. Parallel model calls (calls are sequential in v1). Agent frameworks and Claude Managed Agents (the README chose plain Python orchestration). Servers, Docker images, Kubernetes or any hosting. A Dockerfile is added only if the app is deployed, and no phase here includes that. Anything but the local web interface (§10.2) from Phase 6.

## 2. Functional requirements

| ID | Requirement | Phase |
|---|---|---|
| FR-1 | Turn a free-text request into a validated `TripBrief` (§5.2), asking follow-up questions for missing required fields: origin, destination, dates, travellers, budget. At most 3 question rounds. | 1 |
| FR-2 | Fill missing brief fields from saved preferences (§8) before asking the user. | 1 |
| FR-3 | Save, list, show and delete trips in SQLite. | 1 |
| FR-4 | Set, show and unset preferences in SQLite. Values are validated per key. | 1 |
| FR-5 | Load and validate mock data. `trip-planner data check` reports every error with file and JSON path. | 1 |
| FR-6 | Flight, Stay and Activity agents search the loaded travel data (sample, or live for flights and hotels) with tools and return ranked options that reference data by ID only. Prices always come from data, never from the model. | 2 |
| FR-7 | Code computes every cost and checks every hard constraint (§7). | 3 |
| FR-8 | The Coordinator runs at most `max_rounds` (default 3) rounds of propose, check, critique and counter (§6). | 3 |
| FR-9 | Hard constraints are never traded. Soft preferences are traded in the user's ranked order through scoring (§7.4). | 3 |
| FR-10 | Present 2 or 3 distinct feasible itineraries with labels, totals and plain-language trade-offs (§7.6). If only 1 is feasible, present it and say why there are no others. | 3 |
| FR-11 | If no candidate is feasible, report which hard constraints collide, with figures, and offer ways to relax them (§6.6). | 3 |
| FR-12 | Record every negotiation run and event in SQLite. `trip-planner history` replays them. | 3 |
| FR-13 | Interactive `trip-planner plan`: brief, negotiate, choose, change something, or relax. | 4 |
| FR-14 | Export an itinerary as Markdown. | 4 |
| FR-15 | Enforce per-run limits on model calls and estimated cost (§12). | 1 (wrapper), 3 (per run) |
| FR-16 | Every agent's model, effort and max tokens are configurable (§11). | 1 |
| FR-17 | When `SERPAPI_API_KEY` is set (or `data.source = "live"`), search Google Flights and Google Hotels through SerpApi for the trip's dates, convert the results into the sample-data structures, cache them in SQLite, and label prices with their source and time (§9.1). | 5 |

## 3. Architecture

```text
src/trip_planner/
├── __init__.py
├── cli.py            # argparse entry point: main(argv=None, *, llm=None, today=None, stdin=None, stdout=None) -> int
├── config.py         # load TOML config into Config (Pydantic)
├── db.py             # connection, migrations, repositories
├── ids.py            # new_id(prefix) -> prefix + 8 lowercase hex chars from uuid4
├── llm.py            # LLMClient protocol, AnthropicLLM, FakeLLM, schema conversion, usage and cost
├── models.py         # every Pydantic model in §5
├── data.py           # load and validate data/mock/*.json into MockData
├── constraints.py    # cost breakdown, hard checks, activity trimming
├── scoring.py        # sub-scores, weights, totals, selection, compromise text
├── coordinator.py    # negotiation loop (§6)
├── render.py         # terminal output and Markdown export
├── live.py           # SerpApi client, response conversion, search cache (§9.1)
├── agents/
│   ├── base.py       # shared call helper: builds user payload, calls LLMClient, semantic validation
│   ├── intake.py
│   ├── flight.py
│   ├── stay.py
│   ├── activity.py
│   └── budget.py     # deterministic, no model calls
├── prompts/          # one system prompt per agent: intake.md, flight.md, stay.md, activity.md
└── tools/
    ├── mock.py       # search functions over MockData
    └── specs.py      # ToolSpec definitions wrapping the search functions
data/mock/            # places.json, flights.json, stays.json, activities.json, travel_times.json
data/world_places.json  # 110 cities: airports, coordinates, daily spend; used only with live data
tests/                # see §14
pyproject.toml
```

Dependencies: `anthropic>=2.20`, `pydantic>=2.6`. Dev: `pytest>=8`. Everything else is stdlib (`argparse`, `sqlite3`, `tomllib`, `json`, `datetime`, `importlib.resources`, `logging`, and `urllib.request` for SerpApi). Console script: `trip-planner = "trip_planner.cli:main"`.

Data flow: `cli` → `agents.intake` → `TripBrief` saved by `db` → `coordinator.negotiate(brief, deps)` calls `agents.flight/stay/activity` (through `LLMClient`), `agents.budget`, `constraints`, `scoring`, writes events through `db` → `NegotiationResult` → `render`. With live data on, `cli` first calls `live.load_live`, which replaces the flights and stays in `MockData` for that brief (§9.1).

All dependencies are passed in explicitly (`Deps` dataclass: `config, data, db, llm, today, ids`), so tests can swap `FakeLLM`, an in-memory DB, and a fixed date.

Times: every time in the data is local wall-clock time at the place it refers to (`"HH:MM"`). Durations come from data. No timezone arithmetic anywhere.

Money: integer cents (`int`) everywhere. Display is whole dollars, rounded half up, with thousands separators: `$2,870`.

## 4. Agents

Every model-backed agent call is a single fresh conversation (no history across calls): a static system prompt from `prompts/`, and one user message holding a JSON payload. Output is a Pydantic model returned as a structured output (§10). After schema validation, code runs the agent's **semantic validation**; on failure, one repair turn is allowed (§12).

| Agent | Calls | Input payload | Output model | Tools | Semantic validation |
|---|---|---|---|---|---|
| Intake | `parse`, `revise` | `today`, raw request, Q&A transcript, current partial brief, saved preferences, vocabularies (§5.1) | `IntakeOutput` | `lookup_place` | city codes exist in places; tags, features and types are in the vocabularies; params match `kind` (§5.2) |
| Flight | `propose`, `counter`, `critique` | brief, (counter) its previous `FlightProposal` and open objections addressed to it plus previously rejected ones, (critique) top candidates | `FlightProposal` / `FlightCounter` / `CritiqueOutput` | `search_flights`, `get_flight` | every ID resolves; outbound options depart on `depart_date` and go origin→destination; inbound options depart on `return_date` and go destination→origin; 1-5 options per leg; ranks are 1..n with no gaps; no duplicate IDs |
| Stay | same | same, with `StayProposal` | `StayProposal` / `StayCounter` / `CritiqueOutput` | `search_stays`, `get_stay` | every ID resolves, in the destination city, available for every night; 1-5 options; ranks valid; dates equal arrival date to return date |
| Activity | same | brief, top flight pair and top stay (by Flight's and Stay's rank 1), previous plan and objections when countering | `ActivityProposal` / `ActivityCounter` / `CritiqueOutput` | `search_activities`, `get_activity`, `travel_time` | 1-2 plans; every activity ID exists in the destination; dates within arrival date..return date; start times `HH:MM`; no activity repeated within a plan |
| Budget | deterministic | candidates with `CostBreakdown`, brief | objections (§6.4) | direct calls to `tools/mock.py` | n/a |
| Coordinator | deterministic | everything | `NegotiationResult` | n/a | n/a |

Critique validation (all specialists): at most 3 objections; `target_agent` is not the critic itself; `target_option_id` is an option ID or plan ID currently proposed by `target_agent`; objections duplicating a previously rejected one (same source, target option, and `constraint_ref` or `criterion`) are dropped silently, not repaired.

Counter validation: the response list contains exactly one `ObjectionResponse` for each open objection addressed to the agent; `accept` responses must come with a proposal that differs from the previous one; the proposal passes the same checks as `propose`.

System prompt content (the implementer writes the wording; each prompt must state all of the following):

- **All agents:** the role and what it argues for (README table); the output is JSON matching the schema; refer to options by ID only and never state prices that did not come from a tool; the user's ranked priorities and soft preferences are in the payload and earlier ranks matter more; hard constraints are checked by code, so do not argue about them, just avoid violating them.
- **Intake:** use only the vocabularies given; put anything that fits no constraint kind into `notes`; do not invent dates, budget or origin (leave them null and ask); resolve relative dates against `today` and ask when a month or range is ambiguous; "no X" or "must" phrasing means hard only for the kinds allowed as hard (§5.2), otherwise soft; produce a ranking of priorities only from what the user said; for `revise`, return the full updated brief.
- **Flight, Stay, Activity (propose):** call search tools before answering; return a ranked shortlist that spreads across price and quality so the Coordinator has real trade-offs (for example, include the cheapest option that meets hard constraints).
- **Critique:** only object when a change would clearly improve the plan for the user's top priorities; return an empty list otherwise; one sentence per objection, with numbers.
- **Counter:** answer each objection: `accept` and change the proposal, or `reject` with a one-sentence reason.

## 5. Data models (`models.py`)

Pydantic v2. All models use `model_config = ConfigDict(extra="forbid")`. Types: `date` is `datetime.date`; `HHMM` is `str` validated by regex `^([01]\d|2[0-3]):[0-5]\d$`; `Cents` is `int` with value ≥ 0.

### 5.1 Enums and vocabularies

```text
AgentName      = intake | flight | stay | activity | budget | coordinator | checker
Criterion      = cost | travel_time | flight_times | stay_location | stay_comfort | interests | pace
DEFAULT_PRIORITIES = [cost, stay_location, interests, flight_times, travel_time, stay_comfort, pace]
Pace           = relaxed | moderate | packed            (default moderate)
ConstraintKind = earliest_departure | latest_arrival | max_stops | stay_feature | stay_type
               | max_minutes_to_center | min_stay_rating | accessibility | must_include_activity
Leg            = outbound | return | both
InterestTag    = food | history | old_town | museum | art | music | nightlife | outdoors | beach
               | shopping | architecture | viewpoints | tour | family
StayFeature    = step_free | elevator | 24h_reception | kitchen | breakfast | wifi | air_conditioning | family_rooms
StayType       = hotel | boutique_hotel | guesthouse | apartment | hostel
AccessibilityTag = step_free
ObjectionStatus = open | accepted | rejected | superseded
Outcome        = settled | max_rounds | stalemate | no_feasible | cost_limit | error
```

### 5.2 Brief

| Model | Field | Type | Notes |
|---|---|---|---|
| `Travellers` | `adults` | int | 1-9 |
| | `children` | int | 0-8; adults + children ≤ 9; priced as adults |
| `Constraint` | `id` | str | assigned by code: hard `H1..Hn`, soft `P1..Pn` in list order; model output leaves it `""` |
| | `kind` | ConstraintKind | |
| | `leg` | Leg \| None | required for `earliest_departure`, `latest_arrival`, `max_stops`; else null |
| | `time` | HHMM \| None | required for `earliest_departure`, `latest_arrival` |
| | `number` | float \| None | required for `max_stops` (integer value), `max_minutes_to_center`, `min_stay_rating` (0-5) |
| | `tag` | str \| None | required for `stay_feature` (StayFeature), `stay_type` (StayType), `accessibility` (AccessibilityTag), `must_include_activity` (InterestTag or an activity ID) |
| | `label` | str | user-facing text, ≤ 80 chars, e.g. "No flights before 9am" |
| `TripBrief` | `origin` | str | city code in places.json |
| | `destination` | str | city code, ≠ origin |
| | `depart_date`, `return_date` | date | return > depart; at most 30 days apart |
| | `travellers` | Travellers | |
| | `budget_cents` | Cents | > 0; hard ceiling, includes daily spending when `include_daily_spend` |
| | `include_daily_spend` | bool | default from config `costs.include_daily_spend` |
| | `interests` | list[InterestTag] | may be empty |
| | `pace` | Pace | |
| | `priorities` | list[Criterion] | a permutation of all 7; a partial list from the model is completed by code by appending the missing criteria in `DEFAULT_PRIORITIES` order |
| | `hard` | list[Constraint] | `accessibility` and `must_include_activity` may only be hard; any kind may be hard if the user said must/never/no |
| | `soft` | list[Constraint] | ordered by importance (index 0 most important); `accessibility` not allowed here |
| | `notes` | list[str] | wishes that fit no kind; shown as "Not checked" |
| | `raw_request` | str | original text |

Budget and fixed dates are always hard; they are fields, not list entries. Their IDs are `H-BUDGET` and `H-DATES`.

`TripBriefDraft`: same fields, all optional (`None`), lists default empty. `IntakeQuestion`: `field` (one of `origin, destination, dates, travellers, budget, priorities, other`), `question: str`, `choices: list[str] | None`. `IntakeOutput`: `brief: TripBriefDraft`, `questions: list[IntakeQuestion]` (≤ 5).

### 5.3 Travel options (resolved from data by code)

| Model | Fields |
|---|---|
| `FlightOption` | `id` (`"{schedule_id}@{YYYY-MM-DD}"`), `schedule_id`, `carrier`, `flight_numbers: list[str]`, `origin`, `destination` (airport codes), `depart_date: date`, `depart_time: HHMM`, `arrive_date: date`, `arrive_time: HHMM`, `duration_min: int`, `stops: int`, `stop_airports: list[str]`, `fare_cents_per_person: Cents` |
| `StayOption` | `id` (`"{stay_id}@{check_in}/{check_out}"`), `stay_id`, `name`, `city`, `neighbourhood`, `type: StayType`, `rating: float`, `minutes_to_center: int`, `features: list[StayFeature]`, `unknown_features: list[StayFeature]` (default empty), `check_in_from: HHMM`, `check_in_until: HHMM \| None`, `check_out_by: HHMM`, `max_guests_per_room: int`, `check_in: date`, `check_out: date`, `nightly_cents: list[Cents]` (one per night), `rooms: int` |
| `Activity` | as in activities.json (§9) |

### 5.4 Proposals and negotiation messages

| Model | Fields |
|---|---|
| `RankedOption` | `option_id: str`, `rank: int` (1 = best), `rationale: str` (≤ 200 chars) |
| `FlightProposal` | `outbound: list[RankedOption]`, `inbound: list[RankedOption]`, `notes: str` |
| `StayProposal` | `options: list[RankedOption]`, `notes: str` |
| `PlannedItem` | `activity_id: str`, `start: HHMM`, `note: str \| None` (end = start + duration, computed) |
| `DayPlan` | `date: date`, `items: list[PlannedItem]` |
| `ActivityPlan` | `plan_id: str` (`"P1"`, `"P2"`), `days: list[DayPlan]`, `rank: int` |
| `ActivityProposal` | `plans: list[ActivityPlan]`, `notes: str` |
| `ObjectionDraft` | `target_agent: flight \| stay \| activity`, `target_option_id: str`, `constraint_ref: str \| None` (e.g. `P2`), `criterion: Criterion \| None`, `message: str` (≤ 300), `suggested_change: str \| None` (≤ 200) |
| `CritiqueOutput` | `objections: list[ObjectionDraft]` |
| `Objection` | `id: str` (`"o{round}-{n}"`), `round: int`, `source: AgentName`, `severity: hard \| soft`, `target_agent`, `target_option_id: str \| None`, `constraint_ref`, `criterion`, `message`, `suggested_change`, `evidence: dict[str, int \| float \| str]`, `status: ObjectionStatus` |
| `ObjectionResponse` | `objection_id: str`, `decision: accept \| reject`, `reason: str` (≤ 200) |
| `FlightCounter` / `StayCounter` / `ActivityCounter` | `proposal: <the agent's proposal model>`, `responses: list[ObjectionResponse]` |

Rule: `severity="hard"` only when `source` is `checker` or `budget` (code). Model-written objections are always soft.

### 5.5 Evaluation and results

| Model | Fields |
|---|---|
| `CostBreakdown` | `flights_cents`, `stay_cents`, `activities_cents`, `daily_spend_cents`, `total_cents`, `budget_cents`, `remaining_cents: int` (may be negative) |
| `Violation` | `constraint_id: str` (`H-BUDGET`, `H-DATES`, `H1..`, `S1..S5`), `target_agent`, `target_option_id: str \| None`, `message: str`, `evidence: dict` |
| `DroppedItem` | `activity_id`, `date`, `reason: str` |
| `ScoreBreakdown` | `subscores: dict[Criterion, float]`, `weights: dict[Criterion, float]`, `criteria_score`, `preference_score`, `total: float`, `soft_met: list[str]`, `soft_missed: list[str]` (constraint IDs) |
| `Candidate` | `id: str` (`"{out_id}|{in_id}|{stay_id}|{plan_id}"`), `outbound: FlightOption`, `inbound: FlightOption`, `stay: StayOption`, `plan: ActivityPlan` (after trimming), `dropped: list[DroppedItem]`, `cost: CostBreakdown`, `violations: list[Violation]`, `unverified: list[Unverified]` (`Unverified` = `constraint_id: str` (a hard-constraint ID, `S1`, or `OPENING` for unknown opening hours), `target_option_id: str`, `field: str`, `message: str`), `feasible: bool`, `score: ScoreBreakdown \| None` (only for feasible) |
| `Compromise` | `text: str`, `criterion: Criterion \| None`, `delta_cents: int \| None`, `delta_minutes: int \| None`, `source: negotiation \| selection \| preference \| trimming` |
| `Itinerary` | `id: str` (`i` + 8 hex), `letter: A \| B \| C`, `label: str` (`balanced`, `cheapest`, `best <criterion words>`), `candidate: Candidate`, `compromises: list[Compromise]`, `not_checked: list[str]`, `source_note: str` (empty with sample data; §9.1) |
| `Collision` | `constraint_ids: list[str]`, `explanation: str`, `relax_options: list[RelaxOption]` |
| `RelaxOption` | `key: str`, `description: str`, `patch: dict` (field → new value for `TripBrief`, or `{"remove_hard": "H2"}`) |
| `NegotiationResult` | `run_id`, `outcome: Outcome`, `rounds: int`, `itineraries: list[Itinerary]`, `collisions: list[Collision]`, `message: str`, `usage: UsageTotals` |
| `UsageTotals` | `calls: int`, `input_tokens: int`, `output_tokens: int`, `est_cost_usd: float` |

## 6. Negotiation protocol (`coordinator.py`)

### 6.1 State

The Coordinator holds: current proposals (one per specialist), all objections with status, the latest candidate pool, round number, and the run's usage totals. Each state change is also written as an event (§8).

### 6.2 Round structure

For `r = 1 .. max_rounds`:

1. **Propose / counter.**
   - `r = 1`: Flight `propose`, then Stay `propose`, then Activity `propose` (Activity receives rank-1 outbound, inbound and stay).
   - `r > 1`: for each of Flight, Stay, Activity (in that order) that has at least one `open` objection addressed to it, call `counter`. Apply responses: `accept` → objection `accepted`; `reject` → `rejected`. Replace the proposal. If Flight's or Stay's rank-1 option changed and Activity had no objections, Activity's plan is kept (not re-requested).
   - **Stalemate:** if `r > 1` and no proposal changed in this step, stop with outcome `stalemate` using the previous round's pool.
2. **Assemble** (code): candidates = top `k_out` outbound × top `k_in` inbound × top `k_stay` stays × all activity plans (defaults 3 × 3 × 5 × ≤2 = ≤ 90).
3. **Check** (code, §7): cost, violations, activity trimming, feasibility; score feasible candidates; run selection (§7.5) to get the selected set (≤ `options_to_present`).
4. **Code objections** (§6.4) from the checker and Budget, only if `feasible_count < min_options`.
5. **Critique** (only if `r < max_rounds`): Flight, Stay, Activity each `critique` the selected set (or, if fewer than `min_options` are feasible, the top 3 candidates by `criteria_score` computed ignoring feasibility). New objections get status `open`. Any older `open` objection whose target option is no longer proposed becomes `superseded`.
6. **Settle check:** stop with `settled` if `feasible_count ≥ min_options` and steps 4-5 produced zero new objections. Otherwise, if `r == max_rounds`, stop with `max_rounds` (or `no_feasible` if `feasible_count == 0`).

After stopping: `feasible_count == 0` → outcome `no_feasible` (§6.6). Otherwise present the selection from the final pool.

### 6.3 Objection format

See `Objection` (§5.4). Code-generated objections fill `evidence` with numbers (e.g. `{"over_budget_cents": 18000}`, `{"arrival": "23:40", "check_in_until": "22:00"}`). Model-generated ones get `evidence = {}`.

### 6.4 Code objections (checker and Budget)

Considered only when `feasible_count < min_options`. Take the 3 infeasible candidates with the highest `criteria_score` (computed as if feasible). For each violation in them, one objection, deduplicated by `(constraint_id, target_option_id)`:

| Violation | Target agent | Message template |
|---|---|---|
| S1 check-in window | stay | "Arrival {arrive_time} + 60 min is after check-in closes at {check_in_until} at {stay}. Prefer a stay with 24h reception or later check-in." |
| H-BUDGET | Budget logic below | |
| `earliest_departure`, `latest_arrival`, `max_stops` | flight | "{option} breaks {label}." |
| `stay_feature`, `stay_type`, `max_minutes_to_center`, `min_stay_rating`, `accessibility` (stay part) | stay | "{option} breaks {label}." |
| `must_include_activity`, `accessibility` (activity part) | activity | "{plan} breaks {label}." |
| S2-S5 | the agent owning the option | rule message |

**Budget (agents/budget.py):** if no candidate meets `H-BUDGET`, let `overage = min(total_cents over all candidates) − budget_cents`. For each specialist compute `savings[agent]` = (cost component of the cheapest candidate attributable to that agent's proposed option) − (cost of the cheapest option available in the loaded travel data (sample, or live flights and hotels) for the same dates and the brief's hard constraints, found by calling `tools/mock.py` directly). Sort agents by savings descending; emit one hard objection per agent, in order, until cumulative savings ≥ overage or agents run out. Evidence: `{"overage_cents", "potential_savings_cents", "cheapest_available_id"}`. If total savings < overage, the Budget agent also sets a flag that feeds §6.6.

### 6.5 Hard vs soft

- Hard: `H-BUDGET`, `H-DATES`, every `brief.hard` entry, and system rules S1-S5. Code only. Never traded.
- Soft: `brief.soft` entries and the seven criteria. They affect only the score (§7.4) and objections. Trading happens through scoring: a candidate that misses a lower-ranked preference to meet a higher-ranked one scores higher.

### 6.6 No feasible plan

1. For every candidate, `V = set of violated constraint IDs`. Let `k = min |V|`. Collect the distinct sets with `|V| = k` (at most 3, ordered by the best `criteria_score` among their candidates).
2. For each set, build a `Collision` with an explanation and figures, e.g. "Cheapest plan is $3,240, $240 over your $3,000 budget, because the only flights after 9am cost $380 more."
3. `relax_options`, generated by code:
   - `H-BUDGET`: "Raise budget to ${X}", X = min total among candidates whose only violation is H-BUDGET (else min total overall), rounded up to the next $10.
   - `earliest_departure`/`latest_arrival`: the nearest time that makes at least one more candidate pass.
   - `max_stops`: allow `number + 1`.
   - `stay_feature`, `stay_type`, `max_minutes_to_center`, `min_stay_rating`, `must_include_activity`: "Make '{label}' a preference instead of a requirement" (moves it to the end of `soft`).
   - `H-DATES`, `accessibility`, S1-S5: no automatic option. The user may change them only by free text through Intake `revise`, and the CLI asks for explicit confirmation when a revised brief removes or weakens an `accessibility` constraint.
4. The run is saved with outcome `no_feasible`; trip status `no_feasible`.

### 6.7 Termination summary

Stops on the first of: settled; stalemate; `max_rounds` reached; cost or call limit reached (`cost_limit`, present the best available pool if it has feasible candidates); unrecoverable error (`error`, nothing presented).

## 7. Deterministic checks and scoring

### 7.1 Cost (`constraints.cost_breakdown`)

- `travellers = adults + children`; `rooms = ceil(travellers / max_guests_per_room)`.
- `flights = (outbound.fare + inbound.fare) × travellers`.
- Live hotels: `max_guests_per_room = 2`, and every night costs the same rate (§9.1).
- `stay = sum(nightly_cents) × rooms`; nights run from `outbound.arrive_date` to `return_date`.
- `activities = sum(price_cents_per_person of kept items) × travellers`.
- `daily_spend = destination.daily_spend_cents_per_person × travellers × nights` if `include_daily_spend`, else 0.
- `total` = sum; `remaining = budget − total`.

### 7.2 Hard checks (`constraints.check_candidate`)

Every rule returns `pass`, `fail` or `unknown`. `unknown` means the option lacks a fact the rule needs. It happens only with live data: live hotels have `check_in_until = None` and list every feature they do not advertise in `unknown_features` (§9.1). Sample data supplies every field. To allow this, the §5.3 models declare `check_in_until`, `opening_hours` and `step_free` as nullable, and `StayOption` has `unknown_features: list[StayFeature]` (default empty); the mock loader still requires every field and rejects null. `unknown` never counts as `pass`:
- `accessibility` unknown is treated as `fail`: a `Violation` with the message "Step-free access not confirmed for {option}" (Q13).
- Any other hard rule unknown (including S1) adds an `Unverified` entry. The candidate stays feasible, and every itinerary that contains it lists the entry under "Not checked", e.g. "Not checked: check-in closing time at {stay}; you arrive at 23:40." (Q14)
- A soft rule that is unknown counts as not met (§7.4) and is listed under "Not checked".

| ID | Rule |
|---|---|
| H-BUDGET | `total ≤ budget` |
| H-DATES | outbound `depart_date == brief.depart_date`; inbound `depart_date == brief.return_date` |
| `earliest_departure` | `depart_time ≥ time` on the given leg(s) |
| `latest_arrival` | `arrive_time ≤ time` on the given leg(s) (compare times only; an arrival on the next day counts by its time) |
| `max_stops` | `stops ≤ number` on the given leg(s) |
| `stay_feature` | tag in stay features |
| `stay_type` | stay type equals tag (live hotels: the type is guessed from the name and is never `boutique_hotel`, §9.1) |
| `max_minutes_to_center` | `minutes_to_center ≤ number` |
| `min_stay_rating` | `rating ≥ number` |
| `accessibility` (`step_free`) | stay has `step_free`; every kept activity has `step_free: true` |
| `must_include_activity` | at least one kept item has that ID, or that tag |
| S1 check-in | `outbound.arrive_time + 60 min ≤ stay.check_in_until`, unless the stay has `24h_reception`. Compare as minutes after midnight of the arrival date, so 23:40 + 60 = 1480 fails against any `check_in_until`. Arriving before `check_in_from` is not a violation. |
| S2 data validity | every option ID resolves; flight operates that weekday and date range; stay available every night |
| S3 nights | `nights ≥ 1` |
| S4 return order | `(return_date, inbound.depart_time) > (outbound.arrive_date, outbound.arrive_time)` |
| S5 route | outbound origin is an airport of `brief.origin` and destination an airport of `brief.destination`; inbound the reverse |

### 7.3 Activity trimming (before checks)

For each candidate, walk the plan day by day in start-time order and drop an item (recording a `DroppedItem` with reason) if it: falls outside the activity's opening hours that weekday; starts before `outbound.arrive_time + 120 min` on the arrival date; ends after `inbound.depart_time − 180 min` on the return date; is on a date outside arrival date..return date; or starts before the previous kept item's end plus travel time between their neighbourhoods (`travel_times.json`, 0 within a neighbourhood, 30 if the pair is missing). Trimming never creates a violation by itself; `must_include_activity` is checked after trimming.

### 7.4 Scoring (`scoring.py`, feasible candidates only)

Sub-scores in [0, 1]. "Normalise" means `(max − x)/(max − min)` over the feasible pool, or 1.0 when `max == min`.

| Criterion | Sub-score |
|---|---|
| cost | normalise `total_cents` |
| travel_time | normalise outbound + inbound `duration_min` |
| flight_times | mean over both legs of leg comfort: start at 1.0; −0.5 if departure is outside 08:00-22:30; −0.5 if arrival is outside 07:00-23:00; −0.25 per stop; floor 0 |
| stay_location | normalise `minutes_to_center` |
| stay_comfort | `rating / 5` |
| interests | share of `brief.interests` covered by at least one kept item's tags; 1.0 if no interests |
| pace | excluding arrival and return dates: `1 − mean(min(1, |hours_d − target| / target))` with target relaxed 3, moderate 5, packed 8 hours; 1.0 if no full days |

- Weights: with priorities `c_0..c_6`, `w_i = (7 − i) / 28`.
- `criteria_score = Σ w_c × s_c`.
- `preference_score`: with soft list `p_0..p_{m−1}`, `v_j = m − j`; `= Σ v_j × met_j / Σ v_j`, 1.0 if `m = 0`. A soft constraint is met only if the hard rule of the same kind (§7.2) returns `pass`; `unknown` counts as not met.
- `total = 0.7 × criteria_score + 0.3 × preference_score` (weights in config).
- Ties: higher total, then lower `total_cents`, then lexicographically smaller candidate ID.

### 7.5 Selection

Two candidates are **distinct** if they differ in outbound, inbound or stay. In order:

- **A "balanced"**: highest total.
- **B "cheapest"**: lowest `total_cents` among candidates distinct from A (if its total is not lower than A's, skip B).
- **C "best {criterion}"**: for the user's top priority criterion that is not `cost`, the highest sub-score among candidates distinct from A and B (ties broken by total). If none, the next-highest total distinct from A and B, labelled "runner-up".

Letters are assigned in presented order. Present at most `options_to_present` (default 3).

### 7.6 Compromise text (deterministic templates)

| Source | When | Template |
|---|---|---|
| selection | B or C vs A: flight time longer and cheaper | "Trade-off in {L}: {N} extra hours of travel to save ${X}." (`N` = round(Δmin/60); use "1 extra hour"; under 60 min use "{M} extra minutes") |
| selection | B or C vs A: more stops | "Trade-off in {L}: {n} more stop(s) to save ${X}." |
| selection | B or C vs A: stay farther and cheaper | "Trade-off in {L}: a {M}-minute-farther hotel to save ${X}." |
| selection | B or C vs A: costs more | "{L} costs ${X} more for a better {criterion words}." |
| negotiation | an accepted objection changed this itinerary's option | "{Agent} changed {old name} to {new name}: {reason}" (for stays with Δ minutes and Δ cost: "Chose a {M}-minute-farther hotel to save ${X}.") |
| preference | a soft constraint missed | "Did not meet preference: {label}." |
| trimming | dropped item | "Dropped {activity name} on {date}: {reason}." |

`not_checked` = `brief.notes`, plus one line per `Unverified` entry and per soft rule that returned `unknown`. Criterion words: cost→"price", travel_time→"travel time", flight_times→"flight times", stay_location→"location", stay_comfort→"hotel comfort", interests→"match with your interests", pace→"pace".

## 8. SQLite (`db.py`)

Default path `~/.trip-planner/trips.db` (directory created on first use), overridden by `--db` or config `storage.db_path`. On connect: `PRAGMA foreign_keys = ON; PRAGMA journal_mode = WAL;`. Migrations are ordered SQL scripts; the current version is `PRAGMA user_version`; each migration runs in one transaction. Timestamps are UTC ISO 8601 text. JSON columns hold `model_dump_json()` output.

```sql
-- Migration 1 (Phase 1)
CREATE TABLE preferences (
  key         TEXT PRIMARY KEY,
  value_json  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE TABLE trips (
  id                     TEXT PRIMARY KEY,           -- t + 8 hex
  title                  TEXT NOT NULL,
  status                 TEXT NOT NULL CHECK (status IN ('draft','planned','no_feasible','approved')),
  brief_json             TEXT NOT NULL,
  chosen_itinerary_id    TEXT,                       -- no FK until migration 2 creates itineraries
  created_at             TEXT NOT NULL,
  updated_at             TEXT NOT NULL
);

-- Migration 2 (Phase 3)
CREATE TABLE negotiation_runs (
  id             TEXT PRIMARY KEY,                   -- r + 8 hex
  trip_id        TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
  brief_json     TEXT NOT NULL,                      -- brief as used by this run
  started_at     TEXT NOT NULL,
  finished_at    TEXT,
  outcome        TEXT CHECK (outcome IN ('settled','max_rounds','stalemate','no_feasible','cost_limit','error')),
  rounds         INTEGER NOT NULL DEFAULT 0,
  llm_calls      INTEGER NOT NULL DEFAULT 0,
  input_tokens   INTEGER NOT NULL DEFAULT 0,
  output_tokens  INTEGER NOT NULL DEFAULT 0,
  est_cost_usd   REAL NOT NULL DEFAULT 0,
  config_json    TEXT NOT NULL,                      -- models, efforts, limits used
  error          TEXT
);
CREATE TABLE negotiation_events (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id       TEXT NOT NULL REFERENCES negotiation_runs(id) ON DELETE CASCADE,
  seq          INTEGER NOT NULL,
  round        INTEGER NOT NULL,
  phase        TEXT NOT NULL CHECK (phase IN ('propose','counter','assemble','check','objection','critique','settle','llm','error')),
  agent        TEXT NOT NULL,
  kind         TEXT NOT NULL,     -- proposal | objection | response | violation_summary | decision | llm_call | error
  payload_json TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  UNIQUE (run_id, seq)
);
CREATE TABLE itineraries (
  id              TEXT PRIMARY KEY,                  -- i + 8 hex
  run_id          TEXT NOT NULL REFERENCES negotiation_runs(id) ON DELETE CASCADE,
  trip_id         TEXT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
  letter          TEXT NOT NULL,
  label           TEXT NOT NULL,
  total_cents     INTEGER NOT NULL,
  score           REAL NOT NULL,
  itinerary_json  TEXT NOT NULL,
  created_at      TEXT NOT NULL
);
CREATE INDEX idx_runs_trip ON negotiation_runs(trip_id);
CREATE INDEX idx_events_run ON negotiation_events(run_id, seq);
CREATE INDEX idx_itin_trip ON itineraries(trip_id);

-- Migration 3 (Phase 5 part 1; written by live.SerpApi)
CREATE TABLE search_cache (
  provider       TEXT NOT NULL,
  query_hash     TEXT NOT NULL,   -- sha256 of canonical JSON of the query
  query_json     TEXT NOT NULL,
  response_json  TEXT NOT NULL,
  fetched_at     TEXT NOT NULL,
  expires_at     TEXT NOT NULL,
  PRIMARY KEY (provider, query_hash)
);
CREATE INDEX idx_cache_expiry ON search_cache(expires_at);
```

Search cache: `provider` is the SerpApi engine (`google_flights`, `google_hotels`). `query_hash` is the sha256 of the request parameters as JSON with sorted keys; the API key is not one of them. TTLs are constants in `live.py`: 15 min for flights, 60 min for hotels. Expired rows are deleted at the start of each search. Error responses are not cached, except SerpApi's "hasn't returned any results", which is stored as an empty result.

The `llm_call` event payload: `{agent, call, model_requested, model_served, request_ids, input_tokens, output_tokens, stop_reason, attempt}`. It never contains prompts or API keys.

Preference keys (`prefs set` validates the value with the listed type; values are given as JSON or, for strings, plain text):

| Key | Type |
|---|---|
| `default_origin` | city code |
| `default_travellers` | Travellers |
| `default_budget_cents` | Cents |
| `default_priorities` | list[Criterion] |
| `default_pace` | Pace |
| `default_interests` | list[InterestTag] |
| `default_hard` | list[Constraint] (e.g. accessibility) |
| `default_soft` | list[Constraint] |

Repositories: `PrefsRepo(get_all, set, unset)`, `TripRepo(create, get, list, update_brief, set_status, choose, delete)`, `RunRepo(start, add_event, finish, get, list_for_trip, events)`, `ItineraryRepo(save_many, list_for_run, get)`.

## 9. Travel data: sample (`data/mock/`) and live (§9.1)

All files UTF-8 JSON. `data.py` loads them into Pydantic models and checks cross-references (city codes, neighbourhoods, airports, tags).

```jsonc
// places.json
[{"code": "LIS", "city": "Lisbon", "country": "PT", "airports": ["LIS"],
  "daily_spend_cents_per_person": 9000,
  "neighbourhoods": ["Alfama", "Baixa", "Chiado", "Graça", "Belém", "Bairro Alto"]}]

// flights.json
{"weekend_days": [5, 6, 7], "weekend_multiplier": 1.15,      // ISO weekday 1=Mon
 "schedules": [{"id": "FL-TP218", "carrier": "TAP", "flight_numbers": ["TP218"],
   "origin": "BOS", "destination": "LIS", "depart_time": "21:40", "arrive_time": "08:50",
   "arrive_day_offset": 1, "duration_min": 430, "stops": 0, "stop_airports": [],
   "days_of_week": [1,2,3,4,5,6,7], "valid_from": "2027-04-01", "valid_to": "2027-06-30",
   "base_fare_cents": 64000}]}

// stays.json
[{"id": "ST-LIS-ALF1", "name": "Casa do Largo", "city": "LIS", "neighbourhood": "Alfama",
  "type": "boutique_hotel", "rating": 4.6, "minutes_to_center": 12,
  "features": ["wifi", "breakfast"], "check_in_from": "15:00", "check_in_until": "23:00",
  "check_out_by": "11:00", "max_guests_per_room": 2, "nightly_base_cents": 21000,
  "weekend_multiplier": 1.2, "available_from": "2027-04-01", "available_to": "2027-06-30",
  "blackout_dates": []}]

// activities.json
[{"id": "AC-LIS-FADO1", "name": "Fado dinner in Alfama", "city": "LIS", "neighbourhood": "Alfama",
  "tags": ["food", "music", "old_town"], "duration_min": 150, "price_cents_per_person": 6500,
  "opening_hours": {"3": [["19:00", "23:30"]], "4": [["19:00", "23:30"]]},   // ISO weekday → windows; missing = closed
  "step_free": false}]

// travel_times.json  (minutes, symmetric; key "A|B" with names sorted)
{"LIS": {"Alfama|Baixa": 10, "Alfama|Graça": 8, "Baixa|Belém": 25}}
```

Pricing rules (in `tools/mock.py`): a flight's fare on a date = `base_fare_cents × (weekend_multiplier if the departure weekday is in weekend_days else 1)`, rounded to the nearest 100 cents. A stay night's price = `nightly_base_cents × (weekend_multiplier if the night's weekday is Fri or Sat else 1)`, rounded to the nearest 100. `arrive_date = depart_date + arrive_day_offset`. A stay is available if every night is within `[available_from, available_to)` and not blacked out.

Required content (tests rely on it):

- Places: `BOS` (Boston, airport BOS), `LIS` (Lisbon), `NYC` (airports JFK, EWR), `ROM` (Rome, airport FCO).
- BOS→LIS and LIS→BOS: at least 6 schedules each, including: a nonstop evening departure; a 1-stop option at least $150 cheaper and at least 3 hours longer; a departure before 07:00; an inbound arriving after 23:00 local.
- LIS: at least 10 stays across at least 5 neighbourhoods: at least 2 with `step_free`, 1 with `24h_reception`, 1 guesthouse in Graça with `check_in_until` "22:00" and no 24h reception, 1 apartment with `kitchen`, prices from about $70 to $400 a night.
- LIS: at least 25 activities covering every InterestTag used in tests (food, history, old_town, museum, viewpoints, music), at least 8 `step_free`, some closed on Mondays.
- NYC↔ROM: at least 3 schedules each way, 5 stays, 10 activities (second route for tests).
- One deliberately infeasible fixture brief in `tests/fixtures/` (for example Lisbon, 5 nights, 2 adults, $900) whose cheapest candidate exceeds the budget.

Search tools (`tools/mock.py`, exposed through `tools/specs.py` as strict tools with Pydantic input models):

| Tool | Input | Output (JSON) |
|---|---|---|
| `lookup_place` | `query: str` | up to 5 places matching city name, code or airport, case-insensitive |
| `search_flights` | `origin: str` (city code or airport), `destination: str`, `date: date`, `max_stops: int \| None`, `earliest_departure: HHMM \| None`, `latest_arrival: HHMM \| None` | up to 20 `FlightOption`, sorted by fare, then departure time, then ID |
| `get_flight` | `option_id: str` | one `FlightOption` or error |
| `search_stays` | `city: str`, `check_in: date`, `check_out: date`, `guests: int`, `max_nightly_cents: int \| None`, `required_features: list[StayFeature]`, `neighbourhood: str \| None`, `type: StayType \| None` | up to 20 `StayOption` with `rooms` set, sorted by total price, then ID |
| `get_stay` | `option_id: str` | one `StayOption` or error |
| `search_activities` | `city: str`, `date: date \| None` (open that weekday), `tags: list[InterestTag]`, `neighbourhood: str \| None`, `step_free_only: bool` | up to 20 activities, sorted by price, then ID |
| `get_activity` | `activity_id: str` | one activity or error |
| `travel_time` | `city: str`, `from_neighbourhood: str`, `to_neighbourhood: str` | `{"minutes": int}` |

Invalid input or unknown IDs raise `ToolInputError(message)`; the tool loop returns it as an error tool result (§12).

### 9.1 Live flights and hotels (`live.py`)

- **Source:** config `data.source`. `auto` (default) uses live data when env `SERPAPI_API_KEY` is set, and sample data otherwise. `live` requires the key (`ConfigError`, exit 1, if it is missing). `mock` always uses sample data. Decided once at startup. There is no `Provider` protocol: `live.py` converts results into the sample-data structures, so tools, checks and negotiation are unchanged.
- **Cities:** in live mode `data/world_places.json` (looked up in the parent folder of `data.mock_dir`) is merged into `places`. It holds 110 cities with airports, `latitude`, `longitude`, `daily_spend_cents_per_person` and empty `neighbourhoods`. Sample cities keep their neighbourhoods and gain coordinates. Intake's `lookup_place` knows these cities only in live mode, and also matches a longer query that contains a city name ("New Delhi" finds Delhi). When Intake asks about an origin or destination, the question lists the cities the planner knows (as answer choices when there are 12 or fewer).
- **When:** before each negotiation run (`negotiate`, `plan`, `revise`, relax) and before `debug propose`. `live.load_live(sample, brief, SerpApi(key, conn))` replaces `flights` and `stays` for that brief. Activities, travel times and daily spend stay sample data.
- **Requests:** HTTPS GET `https://serpapi.com/search.json` with stdlib `urllib` and a 60 s timeout. 3 per run before caching:

  | Search | Parameters |
  |---|---|
  | Outbound, return flights | `engine=google_flights`, `type=2` (one way), `departure_id`/`arrival_id` = the city's airports joined by commas, `outbound_date`, `adults=1` (fare per person), `currency=USD`, `hl=en` |
  | Hotels | `engine=google_hotels`, `q="hotels in {city}"`, `check_in_date` = depart date + 1 day if the trip is longer than 1 night, else depart date; `check_out_date` = return date; `adults = min(2, travellers)`; `currency=USD`; `hl=en` |

- **Flights (`parse_flights`):** each result in `best_flights` and `other_flights` becomes a `FlightSchedule` valid only on the searched date:
  - ID: `LV-` + the flight numbers without spaces, joined by `-`.
  - Fields: carrier of the first leg; times from the first departure and last arrival; `arrive_day_offset` from the dates; `duration_min = total_duration`; `stops` = legs − 1; `stop_airports` from layovers.
  - Price: `base_fare_cents = price × 100`, with no weekend multiplier. A round trip is priced as two one-way fares.
  - Skipped: results missing a field, and results departing on another date. For duplicates the lowest fare is kept.
- **Hotels (`parse_hotels`):** a property is kept only if it has a nightly price (`rate_per_night.extracted_lowest`, else `extracted_before_taxes_fees`), GPS coordinates, a rating and a name.
  - ID: `LH-` + the first 10 hex digits of sha1(`property_token`, or the name).
  - `neighbourhood` = the city name.
  - `type` is guessed: vacation rental or "apartment" → apartment; "hostel" → hostel; "guest house", "guesthouse" or "pensão" → guesthouse; otherwise hotel.
  - `rating` is capped at 5.
  - `minutes_to_center = max(1, round(km × 4))`, from the straight-line distance to the city coordinates (an estimate).
  - `features` come from the amenity text: wifi; breakfast unless marked "($)"; air conditioning; kitchen; elevator; 24-hour front desk or reception. Every other feature goes in `unknown_features`.
  - `check_in_from` and `check_out_by` come from the listing, defaulting to 15:00 and 11:00. `check_in_until = None`.
  - `max_guests_per_room = 2`; the same price every night; available from the depart date to the return date.
- **Effect on checks (§7.2):**
  - S1 is `Unverified` for every live hotel that doesn't advertise 24-hour reception.
  - An `accessibility` requirement fails for every live hotel, because step-free access is never parsed.
  - A `stay_feature` requirement on an unadvertised feature is `Unverified`.
- **Labelling:** `MockData.source_note`, copied to every `Itinerary.source_note`, reads: "Flight and hotel prices are from Google Flights and Google Hotels via SerpApi, read around {local time}. Activities and daily spending are sample estimates."
  - It is printed once after the options (§13.1) and replaces "Prices are mock data, not real." in the export (§13.2).
  - Negotiating commands print "Searching live flights and hotels..." in live mode. In sample mode they print "Using sample travel data. Set SERPAPI_API_KEY for live flights and hotels." (both silent with `negotiate --json`).
- **Errors:** HTTP errors, network errors and SerpApi `error` fields raise `LiveDataError` (exit 3, before any run starts). Messages never contain the API key.

## 10. Claude API usage (`llm.py`)

```python
class LLMClient(Protocol):
    def run(self, *, agent: AgentName, call: str, system: str, user: str,
            output_model: type[T], tools: list[ToolSpec],
            validate: Callable[[T], list[str]] | None,
            budget: RunBudget) -> AgentResult[T]: ...
# AgentResult: output: T, usage: UsageTotals, model_served: str, request_ids: list[str]
# ToolSpec: name, description, input_model: type[BaseModel], handler: Callable[[BaseModel], Any]
```

`AnthropicLLM.run` makes the request below, using the official `anthropic` SDK. Client: `anthropic.Anthropic(max_retries=config.api.max_retries, timeout=config.api.timeout_s)`. Credentials resolve from the environment (`ant auth login` profile or `ANTHROPIC_API_KEY`); the app never reads or stores keys itself.

```python
with client.beta.messages.stream(
    model=agent_cfg.model,                       # default "claude-opus-5-5"
    max_tokens=agent_cfg.max_tokens,             # default 32000
    system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
    messages=messages,
    tools=[{"name": t.name, "description": t.description, "strict": True,
            "eager_input_streaming": True,
            "input_schema": to_strict_schema(t.input_model)} for t in tools] or omitted,
    output_config={"effort": agent_cfg.effort,
                   "format": {"type": "json_schema", "schema": to_strict_schema(output_model)}},
    thinking={"type": "adaptive"},
    betas=["server-side-fallback-2026-07-01"],   # only when config api.fallbacks == "default"
    fallbacks="default",                         # only when config api.fallbacks == "default"
) as stream:
    msg = stream.get_final_message()
```

Constraints to respect (from the Claude API reference for these models):

- **No forced tool use.** `tool_choice` `{"type": "any"}` or `{"type": "tool", ...}` returns 400 on `claude-opus-5-5` and `claude-sonnet-5-5`. Never send them. Leave `tool_choice` unset (auto). The prompt tells the agent which tools to use. `{"type": "none"}` is allowed and is used for the final call when the tool budget runs out.
- **Thinking cannot be disabled** on Opus 5.5 (`{"type": "disabled"}` and `budget_tokens` return 400). Always send `{"type": "adaptive"}` and control depth with `output_config.effort` (`low|medium|high|xhigh|max`). Opus 5.5's default effort is `medium`, so always send effort explicitly.
- **No assistant prefill** (400). Structured output comes from `output_config.format`.
- No `temperature`, `top_p`, `top_k` (rejected).
- Within one tool loop, append each `msg.content` to `messages` unchanged (including thinking blocks); never edit earlier turns.
- Tool results for one assistant turn go back in a single user message, one `tool_result` per `tool_use`.
- With `eager_input_streaming`, the API does not validate tool input: validate it with the tool's Pydantic `input_model` before running the handler, and return an error tool result `INVALID_INPUT: {errors}` if it fails.
- Check `stop_reason` before reading content or running tools: `refusal`, `max_tokens`, `tool_use`, `end_turn`, `pause_turn`.
- Allowed models: `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5`. Others are rejected at config load (Q8).

`to_strict_schema(model)`: start from `model.model_json_schema()`; on every object set `additionalProperties: false` and make every property `required` (optional fields are already `anyOf [..., null]`); remove `title`, `default`, `minimum`, `maximum`, `exclusiveMinimum`, `exclusiveMaximum`, `multipleOf`, `minLength`, `maxLength`, `pattern`, `minItems` (except 0 and 1), `maxItems`. Keep `$defs`/`$ref`, `enum`, `const`, `anyOf`, and `format` for `date`, `time`, `date-time`. Removed constraints are still enforced by Pydantic validation after the response. (If the installed SDK provides a public helper that does the same, it may be used instead; record it in §17.)

Loop (one `run`):

1. `messages = [{"role": "user", "content": user}]`; `iterations = 0`.
2. Before each request: `budget.check()` (raises `CostLimitReached`). After each response: add usage to `budget` and to the result.
3. `stop_reason == "tool_use"`: if `iterations == max_tool_iterations` (default 8), append the assistant turn, the tool results, and the text "Tool budget used up. Return your final answer now.", and make one more request with `tool_choice={"type": "none"}`. Otherwise run the tools, append, `iterations += 1`, repeat.
4. `end_turn`: take the text block, `output_model.model_validate_json(text)`, then `validate(output)`. If either fails and no repair has been used: append the assistant turn and a user message "Your output was invalid:\n- {error}\n...\nReturn the corrected JSON only.", repeat. On a second failure raise `AgentOutputError`.
5. `max_tokens`: retry the whole call once with `max_tokens = min(2 × current, 64000)`; if it happens again raise `AgentOutputError`.
6. `refusal`: raise `AgentRefusalError(category=msg.stop_details.category if msg.stop_details else None)`. Branch on `stop_reason`, not on `stop_details`.
7. `pause_turn`: append and continue (counts as an iteration).

Usage per response: `input = input_tokens + (cache_creation_input_tokens or 0) + (cache_read_input_tokens or 0)`; `output = output_tokens`. Estimated cost uses the config price table on `msg.model` (the model that served it, which differs from the requested one after a fallback), charging all input at the full input price (a deliberate over-estimate).

`FakeLLM` (in `llm.py`, used by tests and never by the CLI unless injected): built from a script `dict[(agent, call), list[ScriptItem]]`, consumed in order. A `ScriptItem` is one of: a Pydantic output instance; a callable `(user_payload: dict) -> output`; `FakeToolCalls(calls=[(tool_name, input_dict), ...], then=<item>)`, which runs the real tool handlers (validating input) before yielding `then`; or an exception instance to raise. It still runs `validate` and applies the one-repair rule (a script can supply an invalid output followed by a valid one). It records every call `(agent, call, user_payload)` and charges a fixed configurable usage per call so limit tests work. A missing script entry raises `AssertionError`.

### 10.1 Claude Code backend (`claude_code.py`)

`api.backend = "auto"` uses this backend when a `claude` program is found (`CLAUDE_BIN`, then PATH, then the VS Code extension), otherwise `AnthropicLLM`. It implements the same `LLMClient` protocol.

- Each agent call runs `claude -p --output-format json --system-prompt ... --json-schema ... --model ... --effort ... --tools "" --safe-mode --strict-mcp-config --no-session-persistence --disable-slash-commands`, with the payload on stdin, in an empty temporary folder. Do not use `--bare`: it ignores the plan sign-in.
- API keys, `ANTHROPIC_BASE_URL`, the SerpApi key and the Bedrock and Vertex switches are removed from the child's environment. Before the first call, `claude auth status` must show a signed-in first-party subscription.
- No tools. Each `ToolSpec` has an optional `prefetch(payload)`; its results are added to the payload as `search_results`. Nothing is prefetched for a critique, which already has the candidates.
- Model: the agent's `model`, else `models.default` if set in config, else `claude-sonnet-5-5`.
- An invalid answer gets one repair call, then `AgentOutputError`. A failed call raises `LLMUnavailableError`, or `LLMAuthError` for sign-in problems. There are no automatic retries or refusal fallbacks.
- Token counts are recorded; estimated cost is 0, so only the call limit applies.

### 10.2 Local web interface (`web.py`, `static/index.html`)

`trip-planner serve [--port N]` starts uvicorn on `127.0.0.1` (not configurable). A page of plain HTML and JavaScript, built with DOM calls only (no `innerHTML`), talks to a JSON API. Each request opens its own `cli.App`, so it uses the same config, data, database and model backend as the command line. One model client is shared so the sign-in is checked once.

Guards: the `Host` header must be `127.0.0.1`, `localhost` or `::1`; a request with an `Origin` header from any other host is refused (403); no CORS headers are sent. This is what keeps the Claude Code backend within personal use.

| Endpoint | Purpose |
|---|---|
| `GET /` | the page |
| `GET /api/info` | whether live data is on, and the cities the planner knows |
| `GET /api/trips`, `DELETE /api/trips/{id}` | saved trips |
| `POST /api/drafts {request}` | Intake `parse`; returns `questions` or a `ready` brief |
| `POST /api/drafts/{id}/answers {answers}` | answer the open questions; same reply |
| `POST /api/drafts/{id}/change {change, confirm}` | Intake `revise`; shows the diff; asks for `confirm` before dropping an accessibility requirement |
| `POST /api/drafts/{id}/plan` | save the trip (or update it) and start a job |
| `POST /api/trips/{id}/edit` | open a saved trip as a draft |
| `POST /api/trips/{id}/relax/{n}` | apply relax option n and start a job |
| `GET /api/trips/{id}/stream` | server-sent events: `log`, `event` (text, round, agent, `minor`), then one `done` (`done` or `error`). Replays a finished run; honours `Last-Event-ID`. |
| `GET /api/trips/{id}/result` | options with cost, flights, stay, days, compromises, not-checked notes, relax options, run summary |
| `POST /api/trips/{id}/choose {letter}`, `GET /api/trips/{id}/export?option=A` | choose; download Markdown (§13.2) |

A job runs `App.run_negotiation` on a background thread with its own database connection. Only one job runs at a time (409 otherwise). Errors map to HTTP codes: user, data and config errors 400, unknown trip or draft 404, busy 409, refusal or invalid model output 422, model or SerpApi failure 502; the body is `{"error": text}`. Event text is built from the saved events with IDs and cents replaced (`plain.py`). Screens: describe, questions and brief review, live progress, compare and choose.

## 11. Configuration (`config.py`)

TOML, loaded with `tomllib`. Search order: `--config PATH`, env `TRIP_PLANNER_CONFIG`, `./trip-planner.toml`, `~/.trip-planner/config.toml`; otherwise defaults. Env `TRIP_PLANNER_DB` overrides `storage.db_path`. Env `SERPAPI_API_KEY` holds the SerpApi key; it is never stored in config or the database. Unknown keys are an error.

```toml
[models]
default = "claude-opus-5-5"

[agents.intake]     # each agent: model (default models.default), effort, max_tokens
effort = "low"
max_tokens = 16000
[agents.flight]
effort = "medium"
max_tokens = 32000
[agents.stay]
effort = "medium"
max_tokens = 32000
[agents.activity]
effort = "medium"
max_tokens = 32000

[api]
backend = "auto"              # "auto" | "api" | "claude_code" (§10.1)
max_retries = 2
timeout_s = 600
fallbacks = "default"         # "default" | "off"

[negotiation]
max_rounds = 3
min_options = 2
options_to_present = 3
k_out = 3
k_in = 3
k_stay = 5
criteria_weight = 0.7         # preference weight = 1 - criteria_weight

[limits]
max_tool_iterations = 8
max_llm_calls_per_run = 40
max_cost_usd_per_run = 3.00
max_intake_rounds = 3

[costs]
include_daily_spend = true

[pricing]                     # USD per million tokens, used only for estimates
"claude-opus-5-5"   = { input = 4.00, output = 20.00 }
"claude-sonnet-5-5" = { input = 2.00, output = 10.00 }
"claude-haiku-5-5"  = { input = 0.10, output = 0.50 }

[storage]
db_path = "~/.trip-planner/trips.db"

[data]
mock_dir = "data/mock"        # relative paths resolve against the current directory
source = "auto"               # auto | mock | live (§9.1)
```

## 12. Error handling

| Situation | Behaviour |
|---|---|
| `anthropic.AuthenticationError` | Message: "No valid Claude API credentials. Run `ant auth login` or set ANTHROPIC_API_KEY." Exit 3. |
| `RateLimitError`, `APIStatusError` ≥ 500, `APIConnectionError`, `APITimeoutError` (after SDK retries) | Raise `LLMUnavailableError` with the request ID if any. In a negotiation, finish the run as `error` (events so far kept). Exit 3. |
| `BadRequestError`, `NotFoundError`, `PermissionDeniedError` | Treated as a bug or config error: log the request ID and message, exit 3. |
| Catch order | `AuthenticationError`, `PermissionDeniedError`, `NotFoundError`, `BadRequestError`, `RateLimitError`, `APIStatusError`, `APIConnectionError` (most specific first). |
| Refusal (`stop_reason == "refusal"`, after server fallbacks) | Intake: tell the user the request could not be processed and ask them to rephrase (interactive) or exit 1. Specialist in round 1: run outcome `error`, exit 3. Specialist in counter or critique: keep its previous proposal, treat its objections as `rejected` with reason "agent unavailable", record an `error` event, continue. |
| Invalid output (schema or semantic), after one repair | Same handling as refusal (`AgentOutputError`). |
| Tool input error or unknown ID | Error tool result to the model (`is_error: true`); not a failure. |
| `max_tokens` twice | `AgentOutputError`. |
| Cost or call limit (`RunBudget.check` before each request) | `CostLimitReached`. The Coordinator stops: outcome `cost_limit`; present feasible itineraries from the last complete pool if any, with the message "Stopped early: cost limit of ${X} reached"; else exit 5. |
| SerpApi error (HTTP, network, or an `error` field other than "no results") | `LiveDataError` without the API key in the message; exit 3. |
| `data.source = "live"` without `SERPAPI_API_KEY` | `ConfigError`; exit 1. |
| Mock data invalid | `DataError` listing file and JSON path for each problem; exit 1. |
| Config invalid | `ConfigError` with key path; exit 1. |
| SQLite error | Message with the operation; exit 1. A failed migration rolls back. |
| Ctrl-C | Finish an open run as `error` with `error = "interrupted"`; exit 130. |

Exit codes: 0 ok; 1 user, data or config error; 2 usage (argparse); 3 Claude API or SerpApi error; 4 no feasible plan (non-interactive); 5 cost limit with nothing to present; 130 interrupted.

Logging: `logging` to stderr; WARNING by default, `-v` INFO (one line per phase and per model call with tokens), `-vv` DEBUG. Never log API keys, and do not log prompts above DEBUG.

## 13. CLI (`cli.py`, argparse)

When live data is on, the negotiating commands and `debug propose` load live flights and hotels first (§9.1). Global options: `--config PATH`, `--db PATH`, `--data-dir PATH`, `-v/-vv`.

| Command | Phase | Behaviour |
|---|---|---|
| `data check` | 1 | Validate mock data; print counts per file or the errors. |
| `prefs show` / `prefs set KEY VALUE` / `prefs unset KEY` | 1 | §8 keys. |
| `brief [REQUEST] [--title T] [--no-input]` | 1 | Run Intake (reads REQUEST or prompts), ask questions (max `max_intake_rounds`), print the brief summary, save as `draft`, print the trip ID. `--no-input` fails with exit 1 if questions remain. Title default: "{city} {Mon YYYY}". |
| `trips list` / `trips show ID` / `trips delete ID [--yes]` | 1 | `show` prints the brief; from Phase 3 also runs and itineraries. |
| `debug propose ID --agent flight\|stay\|activity` | 2 | Run one `propose` call against a saved brief and print the proposal with resolved options as JSON. |
| `negotiate ID [--json]` | 3 | Run the Coordinator; print options (§13.1) or collisions; set trip status `planned` or `no_feasible`; exit 4 on no feasible plan. |
| `history ID [--run RUN_ID]` | 3 | List runs (outcome, rounds, calls, est. cost), or replay one run's events in order: one line each, e.g. `r2 counter stay: accepted o1-2 → ST-LIS-BAI2`. |
| `plan [REQUEST]` | 4 | Interactive: brief → confirm (`y` / free-text edit via Intake `revise`) → save → negotiate with progress lines → options → menu `[A/B/C] choose  [d A] details  [c] change something  [q] quit`. On no feasible plan: numbered relax options plus "describe another change". Change and relax start a new run on the same trip. |
| `revise ID "CHANGE"` | 4 | Intake `revise`, show the brief diff, confirm, new run. |
| `choose ID LETTER\|ITIN_ID` | 4 | Letter refers to the latest run. Sets `chosen_itinerary_id`, status `approved`. |
| `export ID [--itinerary LETTER\|ITIN_ID] [-o FILE]` | 4 | Markdown (§13.2) of the chosen itinerary, else option A of the latest run; stdout if no `-o`. |

| `serve [--port N]` | 6 | Local web interface (§10.2) on 127.0.0.1, default port 8000. Ctrl-C stops it. |

`plan` and `brief` print once per session: "Planning calls the Claude API, which is billed per token." With the Claude Code backend: "Planning runs through your Claude Code sign-in and counts against your plan's usage limits."

### 13.1 Options output (matches the README example)

```text
Option A (balanced)   $2,870   evening departure, boutique hotel in Alfama
Option B (cheapest)   $2,410   one stop, guesthouse in Graça
Trade-off in B: 4 extra hours of travel to save $460.
```

Flight phrase: if outbound stops = 0, "{bucket} departure" with bucket by outbound depart time: night 00:00-04:59, morning 05:00-11:59, afternoon 12:00-16:59, evening 17:00-23:59; else "one stop" / "two stops". Stay phrase: "{type words} in {neighbourhood}" (boutique_hotel → "boutique hotel"). Then each itinerary's compromise lines, then `not_checked` lines prefixed "Not checked: ", then the live-data `source_note` once, if any.

### 13.2 Markdown export

```text
# {title}: {origin city} to {destination city}, {depart} to {return}
{travellers} · budget ${budget} · status {status}

## Option {L} ({label}): ${total}
### Cost
| Item | Amount |   (Flights, Stay, Activities, Daily spending, Total, Budget, Remaining)
### Flights
- Outbound {date}: {carrier} {numbers}, {from} {dep} → {to} {arr}{ (+1)}, {stops words}, {duration}
- Return ...
### Stay
{name}, {type words} in {neighbourhood}, rating {r}, {minutes} min to centre, check-in {from}-{until}
### Day by day
#### {Weekday} {date}
- {start}-{end} {activity} ({neighbourhood}) ${price pp}
### Trade-offs and compromises
- ...
### Not checked
- ...

{source_note, or "Prices are mock data, not real."} Check prices, availability, visa, health and entry requirements before booking. Nothing has been booked or paid.
```

## 14. Testing

- `pytest` with no network and no credentials. `tests/conftest.py` sets fixtures: `data` (the real `data/mock`), `db` (fresh file in `tmp_path`), `fake_llm`, `today = date(2027, 1, 15)`, and briefs from `tests/fixtures/*.json`.
- A test marked `@pytest.mark.live` runs only when `TRIP_PLANNER_LIVE_TESTS=1`; it is the only kind allowed to construct `AnthropicLLM` with a real client. Register the marker in `pyproject.toml`.
- `AnthropicLLM` is tested with a stub client object exposing `beta.messages.stream(**kwargs)` as a context manager whose `get_final_message()` returns scripted `SimpleNamespace` messages. Tests assert on the kwargs sent (no `tool_choice` `any`/`tool`, `thinking` adaptive, effort present, `strict` on tools, no sampling params).
- `conftest.py` removes `SERPAPI_API_KEY` for every test. Live-data tests inject a fake `fetch` into `SerpApi` and use canned responses, so they need no network.
- Test files: `test_live_data.py`, `test_models.py`, `test_data.py`, `test_config.py`, `test_db.py`, `test_llm.py`, `test_schema.py`, `test_tools_mock.py`, `test_agents.py`, `test_constraints.py`, `test_scoring.py`, `test_budget.py`, `test_coordinator.py`, `test_render.py`, `test_cli.py`, `test_live.py`.

## 15. Implementation tasks

Each task lists acceptance criteria (AC). "Test" means an automated pytest test that passes without network.

### Phase 1: brief, data models, mock data, storage

**T1.1 Project skeleton.** `pyproject.toml` (setuptools, `src/` layout, Python 3.12: `requires-python = ">=3.12,<3.13"`, managed with uv: `.python-version` containing `3.12`, a committed `uv.lock`, deps §3, `[project.optional-dependencies] dev = ["pytest>=8"]`, console script, pytest marker `live`), package directories from §3, `.gitignore` with `.venv/`, `__pycache__/`, `*.db`, `.env`.
- AC: `uv sync --extra dev` succeeds; `uv run trip-planner --help` exits 0 and lists the Phase 1 commands; `uv run pytest` exits 0.

**T1.2 Models.** Everything in §5 with validators.
- AC: tests for round-trip JSON of every model; `return_date <= depart_date` rejected; trip longer than 30 days rejected; partial priorities are completed in `DEFAULT_PRIORITIES` order; `Constraint` rejects a missing required param for its kind; `accessibility` in `soft` rejected; model-written objection with `severity="hard"` rejected by the factory that converts `ObjectionDraft`.

**T1.3 Mock data and loader.** Files and content from §9, `data.py`, `data check`.
- AC: `trip-planner data check` exits 0 on the shipped data; a test per required-content bullet in §9; tests that a broken reference (unknown neighbourhood, unknown airport, bad `HH:MM`) produces a `DataError` naming file and path.

**T1.4 Config.** §11.
- AC: defaults load with no file; a TOML file overrides one agent's model and effort; unknown key, unknown model, and invalid effort each raise `ConfigError` with the key path; `TRIP_PLANNER_DB` overrides the DB path.

**T1.5 SQLite migration 1 and repositories.** `PrefsRepo`, `TripRepo`.
- AC: a fresh DB reaches `user_version = 1`; re-running migrations is a no-op; trip create/get/list/update/delete work; `prefs set default_pace fast` fails validation; `prefs set default_travellers '{"adults":2,"children":0}'` round-trips.

**T1.6 LLM wrapper.** `llm.py` per §10 including `to_strict_schema`, `RunBudget`, `FakeLLM`, errors.
- AC (stub client): a tool loop with two tool calls then a final answer returns the parsed output and sends both tool results in one user message each turn; invalid JSON then valid JSON succeeds with exactly one repair turn; two invalid outputs raise `AgentOutputError`; `refusal` raises `AgentRefusalError` with the category; `max_tokens` retries once with a doubled limit; reaching `max_tool_iterations` sends a final request with `tool_choice` `none`; invalid tool input yields an `INVALID_INPUT` error result; `RunBudget` raises `CostLimitReached` before a request once the limit is hit; the request kwargs meet every constraint in §10; `to_strict_schema` output for every output and tool-input model has `additionalProperties: false` on all objects and none of the removed keywords.

**T1.7 Intake agent and Phase 1 commands.** `agents/intake.py`, `prompts/intake.md`, `brief`, `prefs`, `trips`.
- AC (FakeLLM): a complete request produces a saved `draft` trip; a request without budget makes the CLI ask the budget question (code adds a templated question if the model omitted it) and the scripted answer completes the brief; a saved `default_origin` means no origin question is asked; `--no-input` with missing fields exits 1; an unknown city code in model output triggers one repair turn; `trips show` prints the brief; `trips delete --yes` removes it.

### Phase 2: specialist agents with search tools

**T2.1 Mock search tools.** `tools/mock.py`, `tools/specs.py` (§9).
- AC: pricing rules (weekend multiplier, rounding) tested; flights not operating on a weekday are excluded; `search_stays` sets `rooms` correctly for 3 guests in 2-person rooms; filters work; sort order is deterministic; unknown IDs raise `ToolInputError`; results are capped at 20.

**T2.2 Agent base.** `agents/base.py`: payload building (JSON with sorted keys, dates ISO), call through `LLMClient`, semantic-validation hook, conversion of `ObjectionDraft` into `Objection`.
- AC: payload for a given brief is byte-identical across runs (cache-friendly); conversion assigns IDs `o{round}-{n}` and `severity="soft"`.

**T2.3 Flight agent.** `propose`, `counter`, `critique`, prompt, semantic validation (§4).
- AC (FakeLLM with `FakeToolCalls`): a valid proposal resolves to `FlightOption`s with data prices; an inbound option on the wrong date triggers repair; an unknown ID triggers repair; a counter missing a response to an open objection triggers repair; a critique objection targeting itself or a non-proposed option is rejected in validation; duplicates of rejected objections are dropped.

**T2.4 Stay agent.** Same structure and ACs adapted to stays (dates must be arrival date to return date; city must be the destination).

**T2.5 Activity agent.** Same structure; receives rank-1 flights and stay.
- AC: as T2.3, plus a plan with a repeated activity or a date outside the trip triggers repair.

**T2.6 `debug propose` command.**
- AC (FakeLLM): prints valid JSON including resolved prices for each agent.

### Phase 3: coordinator, negotiation loop, constraint checks

**T3.1 Constraints.** `constraints.py`: §7.1-7.3.
- AC: table-driven tests for every rule in §7.2 (one pass and one fail case each); cost breakdown for 3 travellers, 2-person rooms, weekend nights; trimming drops items for opening hours, arrival buffer, departure buffer, overlap with travel time, and keeps the rest; `must_include_activity` fails when its only item is trimmed; with options built directly in the test, unknown step-free access gives a `Violation`, unknown check-in closing time gives an `Unverified` entry, and an activity with unknown opening hours is kept and listed as not checked.

**T3.2 Scoring, selection, compromises.** `scoring.py`: §7.4-7.6.
- AC: weights sum to 1; normalisation with a single candidate gives 1.0; tie-break order tested; selection returns A, B, C distinct, skips B when it is not cheaper, falls back to "runner-up"; compromise strings match the templates exactly, including "1 extra hour", "4 extra hours", and "45 extra minutes".

**T3.3 Budget agent.** `agents/budget.py`: §6.4.
- AC: with the infeasible fixture brief, objections target agents in descending savings order with correct `overage_cents` and `potential_savings_cents`; no objections when a candidate is within budget.

**T3.4 Migration 2 and history repositories.**
- AC: upgrading a v1 DB with data to v2 keeps the trips; events get gap-free `seq` from 1 per run; deleting a trip cascades to runs, events and itineraries.

**T3.5 Coordinator.** `coordinator.py`: §6.
- AC (FakeLLM scenario tests, each asserting outcome, rounds, and the event sequence):
  1. Settled in round 1: ≥ 2 feasible, critiques empty → `settled`, 1 round, 3 propose calls + 3 critique calls.
  2. S1 conflict: rank-1 flight arrives 23:40, all proposed stays close check-in at 22:00 → checker objection to stay; stay counter accepts with a 24h-reception stay → `settled` in round 2; the itinerary includes a negotiation compromise.
  3. Soft objection rejected in round 2 and re-raised in round 3 → dropped as duplicate.
  4. Stalemate: every objection rejected → `stalemate`.
  5. Three rounds of new objections → `max_rounds`, no critique calls in round 3.
  6. Infeasible fixture → `no_feasible` with a `Collision` naming `H-BUDGET` and a "Raise budget to $X" option whose X makes at least one candidate pass.
  7. Cost limit reached during round 2 → `cost_limit`, round 1 pool presented.
  8. Stay agent refuses during counter → previous proposal kept, objection `rejected` with "agent unavailable", run continues.
  9. Run, events and itineraries are persisted and match the returned `NegotiationResult`.

**T3.6 `negotiate` and `history` commands.**
- AC (FakeLLM): `negotiate` output for scenario 1 matches §13.1 format; `--json` emits `NegotiationResult`; exit 4 on scenario 6; `history` lists runs and replays events.

### Phase 4: CLI and Markdown export

**T4.1 Rendering.** `render.py`: §13.1 terminal output, brief summary, brief diff, collisions and relax menu.
- AC: golden-text tests for the options block, the brief diff and the collision block.

**T4.2 Markdown export.** §13.2 and `export`.
- AC: golden-file test for a fixture itinerary; `-o` writes the file; the default picks the chosen itinerary, else option A of the latest run.

**T4.3 Interactive `plan`, `revise`, `choose`.**
- AC (FakeLLM + scripted stdin through `cli.main(argv, llm=..., stdin=..., stdout=...)`): full path request → brief confirm → options → choose B → trip `approved` with B's ID; "c" with a change text creates a second run on the same trip; the no-feasible path offers relax options, choosing "Raise budget" re-runs and succeeds; a revision that removes an accessibility constraint asks for confirmation and aborts on "n".

**T4.4 Live smoke test.** `tests/test_live.py` (`live` marker): one `plan --no-input` run on the Lisbon example from the README with `claude-opus-5-5`.
- AC: skipped by default; when enabled, completes with outcome `settled`, `max_rounds` or `stalemate`, at least 2 itineraries, every itinerary passes `check_candidate`, and estimated cost under `max_cost_usd_per_run`.

### Phase 5, part 1: live flights and hotels (built)

**T5.1 SerpApi flights and hotels.** `live.py`, `data/world_places.json`, migration 3, `data.source`, CLI wiring, `Itinerary.source_note` (§9.1).
- AC (`test_live_data.py`, canned responses, no network):
  - Results convert with the fields in §9.1: fare per person, next-day arrival, unknown check-in closing time, `step_free` unknown.
  - Loading the same brief twice makes 3 searches in total.
  - "No results" returns an empty result; other errors raise `LiveDataError`.
  - `plan --no-input` for Paris with the key set prints "Searching live flights", the source note and a "Not checked: check-in closing time" line, and never prints the key. The export carries the source note.
  - `user_version` is 3.
- Not yet verified: any request to the real SerpApi service.

## 16. Later phases (outline)

**Phase 5, part 2 (not built): live activities and calendar export.**
- Flights and hotels are built (§9.1). Remaining:
  - live activities and opening hours;
  - re-check the chosen itinerary's prices before export;
  - `export --ics` (RFC 5545, stdlib text) with flights, stay check-in/out and activities;
  - cache TTLs in config (now constants in `live.py`).
- Facts a provider does not supply are recorded as unknown (§7.2). Trimming (§7.3) already keeps an activity whose opening hours are unknown and lists it under "Not checked".
- Providers (from a web search on 2026-12-10, partly third-party sources):

  | Domain | Provider | Status |
  |---|---|---|
  | Flights, hotels | SerpApi (Google Flights, Google Hotels) | In use, search only. Terms not reviewed (Q12). |
  | Flights | Duffel | Not used: free test mode is a fictional airline; free searches reportedly tied to completed orders. |
  | Stays | LiteAPI (Nuitée Connect) | Not used: sandbox rates not bookable; possible search-to-book limit. |
  | Activities | Viator affiliate Basic API | Candidate for part 2; access process unclear. |
  | Places, opening hours | Google Places | Candidate for part 2; free caps per SKU; check storage terms against `search_cache`. |

  Amadeus self-service APIs closed on 17 July 2026. Weather is not a feature; do not add it.

**Phase 6: web UI and several travellers' preferences.**
- Web UI with FastAPI: built as the local interface in §10.2 (part 1). A thin layer with no planning logic that runs a negotiation as a background job and streams the events written to `negotiation_events` to the browser. A hosted version for other people is not planned; it would need the API backend, accounts and its own spec.
- Group trips: each traveller has their own priorities and soft list; hard constraints are the union; criterion weights are the mean of the travellers' rank weights; report each traveller's preference score next to each option so fairness is visible.

## 17. Implementation notes

(Implementer: append one line per decision the spec left open.)

- SDK: built against `anthropic` 2.20.0, pinned `>=2.20`.
- `TripBriefDraft` has no `raw_request` and `IntakeQuestion.choices` is a list (default empty), to stay within the 16 nullable-parameter limit of structured outputs.
- §6.2 settle rule: a revision made in the last round is not critiqued, so that run ends `max_rounds`, not `settled` (as T3.5 scenario 5 expects).
- §6.2 `min_options` counts distinct outbound/inbound/stay combinations, not candidates.
- Stays are matched by stay ID and re-priced for each candidate's arrival date.
- §6.6 `must_include_activity` cannot be soft (§5.2), so its relax option removes the requirement.
- §7.5 C is labelled "best ..." only if it beats A on that criterion, otherwise "runner-up".
- §7.6 "for better flight times" drops the article.
- A refused counter with no other change ends the run as `stalemate`; the run is not marked `error`.
- T3.5 scenario 3: the duplicate objection is dropped in round 2's critique.
- Unparseable streamed tool input raises `AgentOutputError`.
- No Claude API run yet (T4.4): it costs money and needs credentials.
- The Claude Code backend (§10.1) was added so the app can be run on a Claude plan without an API key.
- `plain.py` rewrites option IDs and cents in the agents' free text to names and dollars when a change is recorded; the agent prompts also ask for plain wording. `_negotiation_compromises` lists each (agent, old, new) change once.
- Web interface (§10.2): `fastapi` and `uvicorn` are dependencies, `httpx` a dev one. Drafts (intake sessions) and jobs live in memory and are lost on restart; trips, runs, events and itineraries are in SQLite. The relax options and the run message are kept only in memory, so after a restart a trip with no options shows its outcome without relax buttons.
- Phase 5, part 1: SerpApi was chosen over the §16 candidates because those expect bookings. Described in §9.1. Not yet run against the real SerpApi service.

## 18. Open questions and assumptions

Assumptions and open questions; the user should confirm or change them.

1. **Budget and Coordinator are code-only** (no model calls). This follows the README rule that code checks prices and hard constraints, and keeps runs cheaper and testable. The trade-off: no model-written cost-saving ideas.
2. **Budget includes daily spending** (food and local transport estimate per person per night from mock data). Set `costs.include_daily_spend = false` if the budget should cover only flights, stay and activities.
3. **Scope limits:** flights only, round trip, one destination, USD only, children priced as adults.
4. **Server-side refusal fallbacks are on by default** (`fallbacks: "default"`, beta header `server-side-fallback-2026-07-01`). A declined request is re-run on another Claude model chosen by Anthropic. Turn off with `api.fallbacks = "off"`. Not yet verified: that the fallback model accepts the same `output_config.format` request unchanged.
5. **Scoring formula** (rank weights, 0.7/0.3 split, comfort windows, pace targets) is a starting point to tune on sample trips.
6. **Wishes the mock data cannot check** (such as the README's "aisle seat") go to "Not checked" rather than being dropped.
7. **SDK version:** built against `anthropic` 2.20.0 (pinned `>=2.20`). Not yet exercised against the real API.
8. **Allowed runtime models** are limited to Opus 5.5, Sonnet 5.5 and Haiku 5.5, because the request shape in §10 is written for them. Other models would need their own thinking and tool-choice rules.
9. **Token prices** in `[pricing]` come from the Claude API reference cached on 2026-11-03 and are used only for estimates. Check current rates on Anthropic's pricing page.
10. **Database location** `~/.trip-planner/trips.db`, single user, no encryption.
11. **Mock dates** are April-June 2027, chosen to cover the README's "Lisbon in May" example. In sample mode, requests for other dates find no options and end in `no_feasible`; live mode searches any date.
12. **SerpApi terms and plan limits** have not been reviewed. Is a search-only app that caches results for up to 60 minutes allowed on the user's plan? Each run uses 3 searches.
13. **Unknown accessibility facts count as failing** (§7.2). This is the safest choice. With live data it excludes every hotel, because step-free access is never parsed. The alternative is to present them flagged "not confirmed".
14. **Other unknown hard facts** (for example check-in closing time) leave the candidate feasible but flagged under "Not checked". The alternative is to exclude such candidates.
15. **Deployment:** no phase includes deploying the app; a Dockerfile is added only if the user decides to deploy it.
16. **Live estimates in hard checks:** `max_minutes_to_center` is judged on an estimate (straight-line km × 4), `min_stay_rating` on Google's rating, and `stay_type` on a type guessed from the name (a `boutique_hotel` requirement fails every live hotel). Should guesses count as unknown instead?
17. **Hotel search dates:** the search assumes arrival the day after departure for trips longer than one night; the nightly rate found is applied to the actual nights.
18. **The Claude Code backend is for personal use.** Anthropic's Claude Code terms do not let developers route other users' requests through plan credentials. Anything shared or hosted must use the API backend.
