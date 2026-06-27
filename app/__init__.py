"""PR Triage Agent - Deterministic test selection for GitHub PRs.

A production-ready agent that:
1. Receives GitHub PR events
2. Reads changed files from GitHub
3. Maps files to impacted services
4. Scores risk deterministically
5. Selects minimal useful test set
6. Optionally sends to UiPath Test Manager
7. Posts results to PR comments
"""

__version__ = "1.0.0"
