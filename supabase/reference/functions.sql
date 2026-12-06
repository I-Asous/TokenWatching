create or replace function public.set_updated_at()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  new.updated_at = now();
  return new;
end;
$$;

create or replace function public.set_finished_at()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if new.status in ('done', 'failed') then
    new.finished_at = now();
  end if;
  return new;
end;
$$;

create or replace function public.get_user_stats(timeframe text, period_start timestamptz default null, period_end timestamptz default null)
returns json
language plpgsql
stable
security invoker
set search_path = ''
as $$
declare
  since timestamptz;
  until_at timestamptz;
  bucket_size interval;
  result json;
begin
  since := coalesce(period_start, case timeframe
    when 'all'   then coalesce((select date_trunc('year', min(inputted_at)) from public.prompt), date_trunc('year', now()))
    when 'day'   then date_trunc('day', now())
    when 'week'  then date_trunc('week', now())
    when 'month' then date_trunc('month', now())
    when 'year'  then date_trunc('year', now())
  end);
  until_at := coalesce(period_end, now());

  bucket_size := case timeframe
    when 'all'   then interval '1 year'
    when 'day'   then interval '1 day'
    when 'week'  then interval '1 day'
    when 'month' then interval '7 days'
    when 'year'  then interval '1 month'
  end;

  if bucket_size is null then
    raise exception 'timeframe must be all, day, week, month, or year';
  end if;

  with picked as (
    select p.prompt_id, p.target, p.inputted_at, r.run_id, a.audit_id, a.token_count,
           o.optimized_prompt_id, o.tokens, o.tokens_saved
    from public.prompt p
    join lateral (
      select r.run_id, r.final_optimized_prompt_id
      from public.orchestration r
      where r.prompt_id = p.prompt_id and r.status = 'done'
      order by r.finished_at desc nulls last, r.run_id desc
      limit 1
    ) r on true
    left join public.audit a             on a.run_id = r.run_id
    left join public.optimized_prompts o on o.optimized_prompt_id = r.final_optimized_prompt_id
    where p.inputted_at >= since and p.inputted_at < until_at
  ),
  issue_kinds as (
    select case
      when i.issue_type like 'High token to word ratio%'                  then 'token_ratio'
      when i.issue_type like '% tokens are politeness, hedging or filler%' then 'filler'
      when i.issue_type like '% tokens are wordy phrases%'                then 'wordy'
      when i.issue_type like '% sentences each ask for the same length%'  then 'repeated_length'
      when i.issue_type like 'Unnecessary blank lines%'                   then 'blank_lines'
      when i.issue_type like 'Long sentences%'                            then 'long_sentences'
      when i.issue_type like 'Dense, complex wording%'                    then 'complex_wording'
      when i.issue_type like 'Lots of adverbs%'                           then 'adverbs'
      when i.issue_type like '% sentence(s) repeat something%'            then 'repeated_sentences'
      else 'other'
    end as issue
    from public.audit_issue i
    where i.audit_id in (
      select distinct on (r.prompt_id) a.audit_id
      from public.orchestration r
      join public.audit a on a.run_id = r.run_id
      where r.prompt_id in (select prompt_id from picked)
      order by r.prompt_id, r.run_id
    )
  ),
  buckets as (
    select s as bucket_start, s + bucket_size as bucket_end
    from generate_series(since, until_at, bucket_size) s
    where s < until_at
  )
  select json_build_object(
    'prompts_sent',          count(*),
    'prompts_optimized',     count(optimized_prompt_id),
    'prompts_left_original', count(*) filter (where optimized_prompt_id is null),
    'tokens_saved',          coalesce(sum(tokens_saved), 0),
    'tokens_used',           coalesce(sum(coalesce(tokens, token_count)), 0),
    'percent_saved',         coalesce(round(100.0 * sum(tokens_saved) / nullif(sum(token_count), 0), 2), 0),
    'avg_percent_saved',     coalesce(round(avg(100.0 * coalesce(tokens_saved, 0) / nullif(token_count, 0)), 2), 0),
    'money_saved',           coalesce(sum(tokens_saved * case target
                                                       when 'claude'  then 2.00
                                                       when 'chatgpt' then 2.00
                                                     end / 1000000), 0),
    'common_issues',         coalesce((
      select json_agg(json_build_object('issue', issue, 'count', n, 'percent', percent) order by n desc, issue)
      from (
        select issue, count(*) as n, round(100.0 * count(*) / sum(count(*)) over (), 2) as percent
        from issue_kinds
        group by issue
      ) counts
    ), '[]'::json),
    'buckets', (
      select json_agg(per_bucket order by per_bucket.start)
      from (
        select b.bucket_start as start,
          count(pk.run_id) as prompts_sent,
          count(pk.optimized_prompt_id) as prompts_optimized,
          count(pk.run_id) filter (where pk.optimized_prompt_id is null) as prompts_left_original,
          coalesce(sum(pk.tokens_saved), 0) as tokens_saved,
          coalesce(sum(coalesce(pk.tokens, pk.token_count)), 0) as tokens_used,
          coalesce(round(100.0 * sum(pk.tokens_saved) / nullif(sum(pk.token_count), 0), 2), 0) as percent_saved,
          coalesce(round(avg(100.0 * coalesce(pk.tokens_saved, 0) / nullif(pk.token_count, 0)), 2), 0) as avg_percent_saved,
          coalesce(sum(pk.tokens_saved * case pk.target when 'claude' then 2.00 when 'chatgpt' then 2.00 end / 1000000), 0) as money_saved
        from buckets b
        left join picked pk on pk.inputted_at >= b.bucket_start and pk.inputted_at < b.bucket_end
        group by b.bucket_start
      ) per_bucket
    )
  )
  into result
  from picked;

  return result;
end;
$$;

revoke all on function public.get_user_stats(text, timestamptz, timestamptz) from public, anon, authenticated;
grant execute on function public.get_user_stats(text, timestamptz, timestamptz) to authenticated;

create or replace function public.get_prompt_details(p_prompt_id bigint)
returns json
language sql
stable
security invoker
set search_path = ''
as $$
  select (
    to_jsonb(p) || jsonb_build_object(
      'prompt_types', coalesce((
        select jsonb_agg(pt.prompt_type order by pt.prompt_type_id)
        from public.prompt_type pt
        where pt.prompt_id = p.prompt_id
      ), '[]'::jsonb),
      'context', coalesce((
        select jsonb_agg(to_jsonb(c) order by c.context_id)
        from public.context c
        where c.prompt_id = p.prompt_id
      ), '[]'::jsonb),
      'runs', coalesce((
        select jsonb_agg(
          to_jsonb(r) || jsonb_build_object(
            'questions', coalesce((
              select jsonb_agg(to_jsonb(q) order by q.asked_at, q.question_id)
              from public.clarifying_question q
              where q.run_id = r.run_id
            ), '[]'::jsonb),
            'audit', (
              select to_jsonb(a) || jsonb_build_object(
                'issues', coalesce((
                  select jsonb_agg(to_jsonb(i) order by i.issue_id)
                  from public.audit_issue i
                  where i.audit_id = a.audit_id
                ), '[]'::jsonb)
              )
              from public.audit a
              where a.run_id = r.run_id
            ),
            'attempts', coalesce((
              select jsonb_agg(
                to_jsonb(op) || jsonb_build_object(
                  'is_final', coalesce(op.optimized_prompt_id = r.final_optimized_prompt_id, false),
                  'validation', (
                    select to_jsonb(v)
                    from public.validation v
                    where v.optimized_prompt_id = op.optimized_prompt_id
                  )
                )
                order by op.created_at, op.optimized_prompt_id
              )
              from public.optimized_prompts op
              where op.run_id = r.run_id
            ), '[]'::jsonb),
            'llm_calls', coalesce((
              select jsonb_agg(to_jsonb(l) order by l.created_at, l.call_id)
              from public.llm_call l
              where l.run_id = r.run_id
            ), '[]'::jsonb),
            'vagueness', (
              select to_jsonb(vg) || jsonb_build_object(
                'signals', coalesce((
                  select jsonb_agg(to_jsonb(s) order by s.signal_id)
                  from public.vagueness_signal s
                  where s.vagueness_id = vg.vagueness_id
                ), '[]'::jsonb)
              )
              from public.vagueness vg
              where vg.run_id = r.run_id
            )
          )
          order by r.started_at, r.run_id
        )
        from public.orchestration r
        where r.prompt_id = p.prompt_id
      ), '[]'::jsonb)
    )
  )::json
  from public.prompt p
  where p.prompt_id = p_prompt_id;
$$;

grant execute on function public.get_prompt_details(bigint) to authenticated;
