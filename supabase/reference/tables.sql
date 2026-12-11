create table public.users (
  user_id text primary key check (length(user_id) > 0),  -- Clerk user id (JWT sub)
  username text,
  email text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table public.prompt (
  prompt_id bigint generated always as identity primary key,
  user_id text not null references public.users (user_id) on delete cascade,
  txt_prompt text not null check (length(txt_prompt) > 0),
  target text check (target in ('chatgpt', 'claude')),  -- site + tokenizer
  inputted_at timestamptz not null default now(),
  unique (user_id, prompt_id)
);

create table public.prompt_type (
  prompt_type_id bigint generated always as identity primary key,
  user_id text not null,
  prompt_id bigint not null,
  prompt_type text not null check (length(prompt_type) > 0),
  unique (prompt_id, prompt_type),
  foreign key (user_id, prompt_id) references public.prompt (user_id, prompt_id) on delete cascade
);

create table public.context (
  context_id bigint generated always as identity primary key,
  user_id text not null,
  prompt_id bigint not null,
  type text not null check (type in ('file', 'text', 'url')),
  file_link text,
  metadata jsonb,
  context_tokens integer check (context_tokens >= 0),  -- null = unknown
  in_context_storage boolean not null default false,
  created_at timestamptz not null default now(),
  foreign key (user_id, prompt_id) references public.prompt (user_id, prompt_id) on delete cascade
);

-- One orchestrator execution of a prompt.
create table public.orchestration (
  run_id bigint generated always as identity primary key,
  user_id text not null,
  prompt_id bigint not null,
  status text not null default 'pending'
    check (status in ('pending', 'auditing', 'optimizing', 'validating', 'done', 'failed')),
  final_optimized_prompt_id bigint unique,  -- null = original kept
  error_stage text check (error_stage in ('auditing', 'optimizing', 'validating', 'other')),
  error_message text,
  reply text,
  ai_pass boolean,
  optimizer_skipped text,
  started_at timestamptz not null default now(),
  finished_at timestamptz,
  updated_at timestamptz not null default now(),
  unique (user_id, run_id),
  foreign key (user_id, prompt_id) references public.prompt (user_id, prompt_id) on delete cascade,
  check (status <> 'failed' or error_message is not null),
  check (finished_at is null or finished_at >= started_at)
);

create table public.clarifying_question (
  question_id bigint generated always as identity primary key,
  user_id text not null,
  run_id bigint not null,
  question text not null,
  answer text,
  asked_at timestamptz not null default now(),
  answered_at timestamptz,
  foreign key (user_id, run_id) references public.orchestration (user_id, run_id) on delete cascade,
  check ((answer is null) = (answered_at is null))
);

create table public.vagueness (
  vagueness_id bigint generated always as identity primary key,
  user_id text not null,
  run_id bigint not null unique,
  level text not null check (level in ('clear', 'somewhat vague', 'vague')),
  score integer not null check (score >= 0),
  created_at timestamptz not null default now(),
  unique (user_id, vagueness_id),
  foreign key (user_id, run_id) references public.orchestration (user_id, run_id) on delete cascade
);

create table public.vagueness_signal (
  signal_id bigint generated always as identity primary key,
  user_id text not null,
  vagueness_id bigint not null,
  kind text not null,
  phrase text not null,
  points integer not null check (points >= 0),
  question text not null default '',
  foreign key (user_id, vagueness_id) references public.vagueness (user_id, vagueness_id) on delete cascade
);

-- One row per Anthropic API call, including failed ones.
create table public.llm_call (
  call_id bigint generated always as identity primary key,
  user_id text not null,
  run_id bigint not null,
  agent text not null check (agent in ('auditor', 'optimizer', 'validator')),
  model text not null,
  input_tokens integer check (input_tokens >= 0),
  output_tokens integer check (output_tokens >= 0),
  cache_read_tokens integer not null default 0 check (cache_read_tokens >= 0),
  cache_write_tokens integer not null default 0 check (cache_write_tokens >= 0),
  cost numeric(12,6) check (cost >= 0),
  latency_ms integer check (latency_ms >= 0),
  succeeded boolean not null,
  error_message text,
  created_at timestamptz not null default now(),
  unique (user_id, call_id),
  foreign key (user_id, run_id) references public.orchestration (user_id, run_id) on delete cascade,
  check (succeeded or error_message is not null),
  check (not succeeded or (input_tokens is not null and output_tokens is not null and cost is not null))
);

create table public.audit (
  audit_id bigint generated always as identity primary key,
  user_id text not null,
  run_id bigint not null unique,
  llm_call_id bigint unique,  -- null = rule checks only
  token_count integer not null check (token_count >= 0),
  estimated_cost numeric(12,6) not null check (estimated_cost >= 0),
  severity text not null check (severity in ('Low', 'Medium', 'High')),
  created_at timestamptz not null default now(),
  unique (user_id, audit_id),
  foreign key (user_id, run_id) references public.orchestration (user_id, run_id) on delete cascade,
  foreign key (user_id, llm_call_id) references public.llm_call (user_id, call_id)
    on delete set null (llm_call_id)
);

-- One row per string in AuditResult.issues.
create table public.audit_issue (
  issue_id bigint generated always as identity primary key,
  user_id text not null,
  audit_id bigint not null,
  issue_type text not null check (length(issue_type) > 0),
  foreign key (user_id, audit_id) references public.audit (user_id, audit_id) on delete cascade
);

create table public.optimized_prompts (
  optimized_prompt_id bigint generated always as identity primary key,
  user_id text not null,
  run_id bigint not null,
  llm_call_id bigint unique,
  feedback_validation_id bigint unique,  -- the rejection this attempt fixed
  txt_prompt text not null check (length(txt_prompt) > 0),
  tokens integer not null check (tokens >= 0),
  tokens_saved integer not null check (tokens_saved >= 0),
  percent_saved numeric(5,2) not null check (percent_saved between 0 and 100),
  unchanged boolean not null default false,
  changes text[] not null default '{}',
  preserved_constraints text[] not null default '{}',
  created_at timestamptz not null default now(),
  unique (user_id, optimized_prompt_id),
  foreign key (user_id, run_id) references public.orchestration (user_id, run_id) on delete cascade,
  foreign key (user_id, llm_call_id) references public.llm_call (user_id, call_id) on delete cascade
);

create table public.validation (
  validation_id bigint generated always as identity primary key,
  user_id text not null,
  optimized_prompt_id bigint not null unique,
  llm_call_id bigint unique,
  score smallint not null check (score between 0 and 10),
  passed boolean not null,
  reasoning text not null,
  react_trace text not null default '',
  created_at timestamptz not null default now(),
  unique (user_id, validation_id),
  foreign key (user_id, optimized_prompt_id)
    references public.optimized_prompts (user_id, optimized_prompt_id) on delete cascade,
  foreign key (user_id, llm_call_id) references public.llm_call (user_id, call_id) on delete cascade
);

-- Circular FKs, added once both sides exist.
alter table public.optimized_prompts
  add foreign key (user_id, feedback_validation_id)
  references public.validation (user_id, validation_id)
  on delete set null (feedback_validation_id);

alter table public.orchestration
  add foreign key (user_id, final_optimized_prompt_id)
  references public.optimized_prompts (user_id, optimized_prompt_id)
  on delete set null (final_optimized_prompt_id);

create trigger set_updated_at before update on public.users
  for each row execute function public.set_updated_at();
create trigger set_updated_at before update on public.orchestration
  for each row execute function public.set_updated_at();
create trigger set_finished_at before update on public.orchestration
  for each row execute function public.set_finished_at();

revoke all on public.users, public.prompt, public.prompt_type, public.context, public.orchestration,
              public.clarifying_question, public.vagueness, public.vagueness_signal, public.llm_call,
              public.audit, public.audit_issue, public.optimized_prompts, public.validation
  from anon, authenticated;

grant select on public.users, public.prompt, public.prompt_type, public.context, public.orchestration,
                public.clarifying_question, public.vagueness, public.vagueness_signal, public.llm_call,
                public.audit, public.audit_issue, public.optimized_prompts, public.validation
  to authenticated;
grant delete on public.prompt to authenticated;

alter table public.users enable row level security;
alter table public.prompt enable row level security;
alter table public.prompt_type enable row level security;
alter table public.context enable row level security;
alter table public.orchestration enable row level security;
alter table public.clarifying_question enable row level security;
alter table public.vagueness enable row level security;
alter table public.vagueness_signal enable row level security;
alter table public.llm_call enable row level security;
alter table public.audit enable row level security;
alter table public.audit_issue enable row level security;
alter table public.optimized_prompts enable row level security;
alter table public.validation enable row level security;

create policy "read own rows" on public.users for select to authenticated using (user_id = (select auth.jwt() ->> 'sub'));
create policy "read own rows" on public.prompt for select to authenticated using (user_id = (select auth.jwt() ->> 'sub'));
create policy "read own rows" on public.prompt_type for select to authenticated using (user_id = (select auth.jwt() ->> 'sub'));
create policy "read own rows" on public.context for select to authenticated using (user_id = (select auth.jwt() ->> 'sub'));
create policy "read own rows" on public.orchestration for select to authenticated using (user_id = (select auth.jwt() ->> 'sub'));
create policy "read own rows" on public.clarifying_question for select to authenticated using (user_id = (select auth.jwt() ->> 'sub'));
create policy "read own rows" on public.vagueness for select to authenticated using (user_id = (select auth.jwt() ->> 'sub'));
create policy "read own rows" on public.vagueness_signal for select to authenticated using (user_id = (select auth.jwt() ->> 'sub'));
create policy "read own rows" on public.llm_call for select to authenticated using (user_id = (select auth.jwt() ->> 'sub'));
create policy "read own rows" on public.audit for select to authenticated using (user_id = (select auth.jwt() ->> 'sub'));
create policy "read own rows" on public.audit_issue for select to authenticated using (user_id = (select auth.jwt() ->> 'sub'));
create policy "read own rows" on public.optimized_prompts for select to authenticated using (user_id = (select auth.jwt() ->> 'sub'));
create policy "read own rows" on public.validation for select to authenticated using (user_id = (select auth.jwt() ->> 'sub'));

create policy "delete own prompts" on public.prompt for delete to authenticated using (user_id = (select auth.jwt() ->> 'sub'));
