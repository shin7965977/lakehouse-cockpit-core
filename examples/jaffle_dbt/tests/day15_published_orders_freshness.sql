{{ config(enabled=var('run_day15_freshness_check', false)) }}

select
    table_name,
    last_published_at,
    checked_at,
    budget_hours,
    round((extract(epoch from (checked_at - last_published_at)) / 3600.0)::numeric, 2) as age_hours
from {{ source('jaffle_governance', 'publication_status') }}
where table_name = 'fct_orders_dbt'
  and checked_at > last_published_at + (budget_hours * interval '1 hour')
