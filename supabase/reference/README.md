# Database reference

What the Token Watching Supabase (Postgres) database looks like right now, so you can read it without a Supabase login.

| File | What's in it |
| --- | --- |
| [tables.sql](tables.sql) | All 13 tables, foreign keys, triggers, grants and row-level security policies |
| [functions.sql](functions.sql) | Trigger functions and the RPC functions the backend calls |
| [views.sql](views.sql) | `prompt_with_optimized`, the history view |
| [clerk-webhook.ts](clerk-webhook.ts) | The Supabase Edge Function that receives Clerk webhooks and creates, updates and deletes rows in `users` |

To recreate the database from scratch you would run `functions.sql`, then `tables.sql`, then `views.sql`. The tables' triggers need the functions to exist first.

## How access works

- **Users** come from Clerk. A Clerk webhook handled in Supabase ([clerk-webhook.ts](clerk-webhook.ts)) keeps `users` in sync. Deleting a user deletes everything they own.
- **Reads:** the backend queries as the logged-in user with their Clerk JWT. Row-level security only returns rows where `user_id` matches the JWT's `sub`.
- **Writes:** only the backend writes, with the service key, which skips row-level security. Users get `select` on every table. The one other thing they can do is `delete` their own prompts, and that delete cascades to everything under the prompt.
- `user_id` is copied onto every table so each security policy checks a single column. Composite foreign keys `(user_id, parent_id)` make sure a child row always has the same `user_id` as its parent.

## Tables

```mermaid
erDiagram
  users ||--o{ prompt : sends
  prompt ||--o{ prompt_type : "tagged as"
  prompt ||--o{ context : "attached to"
  prompt ||--o{ orchestration : "goes through"
  orchestration ||--o{ clarifying_question : asks
  orchestration ||--o| vagueness : scores
  vagueness ||--o{ vagueness_signal : "made of"
  orchestration ||--o{ llm_call : makes
  orchestration ||--o| audit : "audited by"
  audit ||--o{ audit_issue : finds
  orchestration ||--o{ optimized_prompts : "tries"
  optimized_prompts ||--o| validation : "checked by"
  orchestration |o--o| optimized_prompts : "final result"
  validation |o--o| optimized_prompts : "fed back into"
  llm_call |o--o| audit : "made by"
  llm_call |o--o| optimized_prompts : "made by"
  llm_call |o--o| validation : "made by"

  users {
    text user_id PK
    text username
    text email
    timestamptz created_at
    timestamptz updated_at
  }
  prompt {
    bigint prompt_id PK
    text user_id FK
    text txt_prompt
    text target "chatgpt, claude or null"
    timestamptz inputted_at
  }
  prompt_type {
    bigint prompt_type_id PK
    text user_id FK
    bigint prompt_id FK
    text prompt_type
  }
  context {
    bigint context_id PK
    text user_id FK
    bigint prompt_id FK
    text type "file, text or url"
    text file_link
    jsonb metadata
    integer context_tokens
    boolean in_context_storage
    timestamptz created_at
  }
  orchestration {
    bigint run_id PK
    text user_id FK
    bigint prompt_id FK
    text status
    bigint final_optimized_prompt_id FK, UK
    text error_stage
    text error_message
    text reply
    boolean ai_pass
    text optimizer_skipped
    timestamptz started_at
    timestamptz finished_at
    timestamptz updated_at
  }
  clarifying_question {
    bigint question_id PK
    text user_id FK
    bigint run_id FK
    text question
    text answer
    timestamptz asked_at
    timestamptz answered_at
  }
  vagueness {
    bigint vagueness_id PK
    text user_id FK
    bigint run_id FK, UK
    text level "clear, somewhat vague or vague"
    integer score
    timestamptz created_at
  }
  vagueness_signal {
    bigint signal_id PK
    text user_id FK
    bigint vagueness_id FK
    text kind
    text phrase
    integer points
    text question
  }
  llm_call {
    bigint call_id PK
    text user_id FK
    bigint run_id FK
    text agent "auditor, optimizer or validator"
    text model
    integer input_tokens
    integer output_tokens
    integer cache_read_tokens
    integer cache_write_tokens
    numeric cost
    integer latency_ms
    boolean succeeded
    text error_message
    timestamptz created_at
  }
  audit {
    bigint audit_id PK
    text user_id FK
    bigint run_id FK, UK
    bigint llm_call_id FK, UK
    integer token_count
    numeric estimated_cost
    text severity "Low, Medium or High"
    timestamptz created_at
  }
  audit_issue {
    bigint issue_id PK
    text user_id FK
    bigint audit_id FK
    text issue_type
  }
  optimized_prompts {
    bigint optimized_prompt_id PK
    text user_id FK
    bigint run_id FK
    bigint llm_call_id FK, UK
    bigint feedback_validation_id FK, UK
    text txt_prompt
    integer tokens
    integer tokens_saved
    numeric percent_saved
    boolean unchanged
    text[] changes
    text[] preserved_constraints
    timestamptz created_at
  }
  validation {
    bigint validation_id PK
    text user_id FK
    bigint optimized_prompt_id FK, UK
    bigint llm_call_id FK, UK
    smallint score "0 to 10"
    boolean passed
    text reasoning
    text react_trace
    timestamptz created_at
  }
```

| Table | One row is |
| --- | --- |
| `users` | A Clerk user |
| `prompt` | A prompt the user sent, and whether it was for ChatGPT or Claude (`target`, null when no AI site was open) |
| `prompt_type` | One category label for a prompt (a prompt can have several) |
| `context` | A file, text or URL attached to a prompt |
| `orchestration` | One run of the pipeline on a prompt. `status` follows the stages: `pending` → `auditing` → `optimizing` → `validating` → `done` or `failed`. `final_optimized_prompt_id` is the rewrite that was kept (null means the original was kept). `optimizer_skipped` is why the Optimizer wasn't called (e.g. `tooShort`, `notEnglish`), null when it ran. |
| `clarifying_question` | A question the pipeline asked the user during a run, plus their answer |
| `vagueness` | How vague the prompt was for a run (`clear`, `somewhat vague`, `vague`) |
| `vagueness_signal` | One phrase that made the prompt vague, and how many points it added |
| `llm_call` | One model API call in a run (auditor, optimizer or validator), with tokens, cost and latency. Failed calls are saved too. |
| `audit` | The audit of a run: token count, estimated cost, severity |
| `audit_issue` | One problem the audit found |
| `optimized_prompts` | One rewrite attempt in a run, with tokens saved |
| `validation` | The validator's verdict on one rewrite: a score from 0 to 10 and pass/fail. A failed validation is fed into the next attempt (`optimized_prompts.feedback_validation_id`). |

Triggers keep `updated_at` current on `users` and `orchestration`, and set `orchestration.finished_at` when a run's status becomes `done` or `failed`.

## RPC functions

Call these through Supabase's `rpc()`. Both run as the caller (`security invoker`), so row-level security still applies.

| Function | Who can call it | What it returns |
| --- | --- | --- |
| `get_user_stats(timeframe, period_start, period_end)` | Logged-in users | JSON dashboard stats for the current period. `timeframe` is `all`, `day`, `week`, `month` or `year`. The two dates are optional and override the period. Returns totals (prompts sent/optimized, tokens used/saved, percent and money saved, each prompt's savings priced at that prompt's own cost per token), the most common audit issues, and per-bucket numbers for charts. Each prompt counts once, using its latest finished run. |
| `get_prompt_details(p_prompt_id)` | Logged-in users | Everything about one prompt as nested JSON: the prompt, its types and context, then every run with its questions, audit and issues, rewrite attempts and their validations, LLM calls, and vagueness signals. |
## Views

| View | What it returns |
| --- | --- |
| `prompt_with_optimized` | One row per prompt for the history list: the original prompt next to the rewrite from its latest finished run, with token counts, savings, severity and attached context. The rewrite columns are null if no run finished or nothing passed validation. It uses the caller's row-level security. |
