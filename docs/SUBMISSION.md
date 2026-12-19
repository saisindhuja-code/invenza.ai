# Submission checklist

| Requirement | Status | Where |
|---|---|---|
| **GitHub repository** with clean, documented code | Ready to push | [README](../README.md) (setup, roles, features, layout), comments in the code, 125 tests (`pytest -q`), CI in [`.github/workflows/tests.yml`](../.github/workflows/tests.yml) |
| **Demo video** showing the agent in action | To do | Follow *Try this first* in the README |
| **Live project demo** to judges | To do | Same steps; see *Before the live demo* below |
| **Content deliverables**: article, social post, video, for **every** team member | Drafts ready to personalise | [docs/content/](content/): [article](content/article.md), [social posts](content/social-posts.md), [video script](content/video-script.md) |
| **Explanation of how Hindsight memory is used** | Done | [docs/HINDSIGHT.md](HINDSIGHT.md), plus the summary table in the README |

## Before you push

- [ ] `pytest -q` passes.
- [ ] `git status` shows no `.env`, `data/`, `venv/` or `__pycache__/` (all are in `.gitignore`). `data/`
      holds a local login-signing secret and the demo database: never commit or upload it, and leave it
      out of any zip you hand in.
- [ ] Replace the `[brackets]` in the content drafts, and add the repo link.
- [ ] Add a licence file if the rules ask for one.
- [ ] `.env.example` has no real keys in it. It gets pushed; `.env` doesn't.

## Before the live demo

- [ ] `.env` has `HINDSIGHT_API_KEY` and `GROQ_API_KEY`, and the badges at the top say *Hindsight* and *Qwen*.
- [ ] Run *Reset demo data* (Team & logins) so the day starts clean.
- [ ] Try one real bill photo on the *Bills & spend* screen beforehand, so you know how long Groq takes.
- [ ] If Groq's free tier hits its per-minute limit, the chat answers with its built-in rules and says so.
