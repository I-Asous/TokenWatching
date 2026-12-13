-- One row per prompt: its latest finished run and that run's final rewrite
-- (rewrite columns are null if nothing passed or no run has finished).
-- security_invoker makes the table RLS policies apply to whoever queries it.
create view public.prompt_with_optimized
with (security_invoker = true) as
select
  p.prompt_id as org_prompt_id,
  o.optimized_prompt_id,
  p.user_id,
  p.txt_prompt as org_prompt_txt,
  o.txt_prompt as optimized_prompt_txt,
  a.token_count as org_prompt_tokens,
  o.tokens as optimized_prompt_tokens,
  p.inputted_at as org_prompt_input_time,
  o.created_at as optimized_prompt_creation_time,
  o.tokens_saved,
  o.percent_saved,
  a.severity,
  p.target,
  ctx.context
from public.prompt p
left join lateral (
  select r.run_id, r.final_optimized_prompt_id
  from public.orchestration r
  where r.user_id = p.user_id and r.prompt_id = p.prompt_id and r.status = 'done'
  order by r.finished_at desc nulls last, r.run_id desc
  limit 1
) r on true
left join public.audit a on a.run_id = r.run_id
left join public.optimized_prompts o on o.optimized_prompt_id = r.final_optimized_prompt_id
left join lateral (
  select jsonb_agg(to_jsonb(c) - 'user_id' order by c.context_id) as context
  from public.context c
  where c.user_id = p.user_id and c.prompt_id = p.prompt_id
) ctx on true;

revoke all on public.prompt_with_optimized from anon, authenticated;
grant select on public.prompt_with_optimized to authenticated;
