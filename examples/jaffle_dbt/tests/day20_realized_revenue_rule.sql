{{ config(enabled=var('run_day20_checks', false)) }}

select
    order_id,
    status,
    order_total,
    realized_revenue
from {{ source('jaffle_ci', 'fct_orders_pr') }}
where realized_revenue is distinct from
    case when status = 'Completed' then order_total else 0.0 end
