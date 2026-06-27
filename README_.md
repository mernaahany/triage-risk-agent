# PR Triage Agent - Production Ready

A deterministic PR triage system that uses GitHub, risk scoring, and UiPath Test Manager catalog to automatically select minimal useful test sets for pull requests.

## Architecture

```
GitHub PR Event
    ↓
[Fetch PR Context] → Get files and metadata
    ↓
[Map Services] → Match files to services using patterns
    ↓
[Score Risk] → Deterministic scoring (0-100)
    ↓
[Choose Tests] → Select minimal useful test set
    ↓
[Build Result] → Package triage result
    ↓
[Post to GitHub] + [Send to UiPath] + [Return JSON]
```

All scoring and selection is **100% deterministic** — no LLM, no randomness, no UiPath execution trigger.

## Key Features

- ✅ **Deterministic Risk Scoring**: Service weights, criticality, change size, flaky history
- ✅ **File-to-Service Mapping**: Pattern-based mapping via `configs/service_map.yaml`
- ✅ **Test Catalog**: Test ownership from `configs/test_ownership.yaml`
- ✅ **Minimal Test Selection**: Low-risk → impacted only; high-risk → smoke + impacted
- ✅ **GitHub Integration**: Webhook support + PR comments
- ✅ **UiPath Optional**: Catalog source; conditional execution only
- ✅ **Production Code**: Type hints, logging, error handling, small functions
- ✅ **FastAPI**: RESTful endpoints for health, webhooks, and manual triage

## Configuration

### Environment Variables

Copy `.env.example` to `.env` and fill in:

```bash
# GitHub
GITHUB_TOKEN=ghp_xxxx
GITHUB_OWNER=your-org
GITHUB_REPO=your-repo

# UiPath (optional)
UIPATH_TRIGGER_URL=https://...
AUTO_EXECUTE=false

# Triage
MAX_IMPACTED_TESTS=20
MAX_CHANGED_FILES_FOR_MINIMAL=12

# Logging
LOG_LEVEL=INFO
```

### Config Files

#### `configs/service_map.yaml`

Maps file patterns to services:

```yaml
mappings:
  - pattern: "backend/payment/**"
    service: "payment"
    criticality: "high"
  
  - pattern: "frontend/**"
    service: "frontend"
    criticality: "medium"
```

#### `configs/test_ownership.yaml`

Maps services to test cases:

```yaml
services:
  payment:
    tests:
      - TAP-2
      - TAP-11
    requirements:
      - REQ-PAYMENT-1
    priority: high
  
smoke_tests:
  - TAP-1
  - TAP-2

global_fallback_tests:
  - TAP-1
  - TAP-20
```

#### `configs/risk_rules.yaml`

Risk scoring thresholds and weights:

```yaml
service_weights:
  payment: 35
  auth: 30
  frontend: 15

criticality_weights:
  high: 20
  medium: 10
  low: 0

change_size:
  per_file: 2
  per_50_lines: 3

thresholds:
  low: 35
  medium: 65
  high: 85
```

#### `configs/flaky_history.json`

Historical flakiness rates per test:

```json
{
  "TAP-2": 0.05,
  "TAP-6": 0.12,
  "TAP-8": 0.02
}
```

## API Endpoints

### Health Check

```bash
GET /health

→ { "ok": true, "status": "healthy" }
```

### GitHub Webhook

```bash
POST /webhook/github
Headers: X-GitHub-Event: pull_request

# Automatically triggered on PR opened/reopened/synchronize/edited
# Posts comment to PR with triage result
```

### Manual Triage

```bash
POST /triage/run

{
  "owner": "org",
  "repo": "repo",
  "pr_number": 123
}

→ {
  "ok": true,
  "triage_result": { ... },
  "uipath": { ... } or null
}
```

## Risk Scoring Algorithm

Risk score (0-100) is determined by:

1. **Service Base Weight**: From `risk_rules.yaml` service_weights
2. **Criticality Bonus**: High/medium/low from service_map.yaml
3. **Size Penalties**:
   - Per file changed: 2 points
   - Per 50 lines changed: 3 points
4. **Flakiness Penalty**: 
   - If any candidate test has ≥10% flakiness: +8+4 points
   - If any candidate test has ≥5% flakiness: +8 points
5. **Final Score**: `min(100, base + criticality + size + flaky)`

Classification:
- Low risk: < 35
- Medium risk: 35-64
- High risk: ≥ 85

## Test Selection Strategy

1. **Docs-only change**: Smoke tests only
2. **No mapped services**: Global fallback tests
3. **Large diff (>max_changed_files_for_minimal)**: Smoke + impacted tests
4. **High risk (score ≥ 85)**: Smoke + impacted tests
5. **Medium risk (score ≥ 65)**: Smoke + impacted tests
6. **Low risk (score < 65)**: Impacted tests only

Always capped at `MAX_IMPACTED_TESTS`.

## Core Modules

### `app/models.py`

Data models (Pydantic):
- `PRContext`: GitHub PR metadata
- `ChangedFile`: PR file change
- `ServiceMatch`: Service impacted by PR
- `TriageResult`: Final triage output
- `TriageState`: LangGraph workflow state

### `app/core/test_catalog.py`

Loads and queries test ownership from `configs/test_ownership.yaml`:
- `tests_for_services()`: Get tests by service
- `tests_for_requirements()`: Get tests by requirement
- `smoke()`: Get smoke tests
- `fallback()`: Get fallback tests

### `app/core/service_mapper.py`

Maps file paths to services using patterns:
- `map_files()`: Match files to services
- Tracks unmapped files

### `app/core/risk_scorer.py`

Deterministic risk scoring:
- `score()`: Calculate risk score and breakdown
- `classify()`: Classify to low/medium/high band
- `get_risk_band()`: Return RiskBand enum

### `app/core/selector.py`

Deterministic test selection:
- `select()`: Choose tests based on risk, size, services
- Implements all selection strategies

### `app/graph.py`

LangGraph orchestration layer:
- `fetch_pr_context()`: Get PR from GitHub
- `map_services()`: Map files to services
- `score_change()`: Score risk
- `choose_tests()`: Select tests
- `build_result()`: Package result
- `build_graph()`: Compile workflow

### `app/integrations/github_client.py`

GitHub API client:
- `get_pull_request()`: Fetch PR metadata
- `get_pull_request_files()`: Fetch file changes
- `post_pr_comment()`: Post comment to PR

### `app/integrations/uipath_client.py`

UiPath integration (optional):
- `send_triage_result()`: Send if AUTO_EXECUTE=true
- Treats UiPath as catalog source only

### `app/api/`

FastAPI endpoints:
- `health.py`: `/health`
- `github_webhook.py`: `POST /webhook/github`
- `triage.py`: `POST /triage/run`
- `main.py`: FastAPI app factory

## Development

### Install Dependencies

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### Run Locally

```bash
# Start server
uvicorn app.api.main:app --reload --host 0.0.0.0 --port 8000

# Check health
curl http://localhost:8000/health

# Trigger manual triage
curl -X POST http://localhost:8000/triage/run \
  -H "Content-Type: application/json" \
  -d '{"owner":"org","repo":"repo","pr_number":123}'
```

### Testing

```bash
# Example: Score a hypothetical PR
python -c "
from app.core.service_mapper import ServiceMapper
from app.core.risk_scorer import RiskScorer
from app.models import ChangedFile

files = [
    ChangedFile(filename='backend/payment/service.py', additions=50, deletions=10),
    ChangedFile(filename='backend/payment/models.py', additions=100, deletions=20),
]
mapper = ServiceMapper()
scorer = RiskScorer()

matches = mapper.map_files(files)
score, breakdown = scorer.score(matches, files, [])
print(f'Risk score: {score}')
for bd in breakdown:
    print(f'  {bd.service}: {bd.score} - {bd.reason}')
"
```

## Docker

```dockerfile
FROM python:3.11-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

```bash
docker build -t pr-triage-agent .
docker run -p 8000:8000 --env-file .env pr-triage-agent
```

## GitHub Actions

Webhook setup in GitHub:

1. Go to repo → Settings → Webhooks → Add webhook
2. Payload URL: `https://your-server.com/webhook/github`
3. Content type: `application/json`
4. Events: `Pull requests`
5. Active: ✅

## Production Checklist

- [ ] Configure `.env` with real credentials
- [ ] Update `configs/service_map.yaml` for your services
- [ ] Update `configs/test_ownership.yaml` with your test catalog
- [ ] Update `configs/risk_rules.yaml` with your risk thresholds
- [ ] Populate `configs/flaky_history.json` from historical data
- [ ] Deploy FastAPI app (Docker, Cloud Run, etc.)
- [ ] Configure GitHub webhook
- [ ] Test with a sample PR
- [ ] Monitor logs for errors
- [ ] Set up UiPath integration (optional)
- [ ] Set up Slack notifications (optional for v2)

## Future Enhancements

- [ ] Slack notifications for high-risk PRs
- [ ] LLM-based decision explanations
- [ ] Test result feedback loop
- [ ] Custom selection strategies per team
- [ ] Performance analytics dashboard
- [ ] Advanced pattern matching (regex, code analysis)

## License

Proprietary - UiPath Hackathon 2024

## Support

For issues or questions, contact the team.
