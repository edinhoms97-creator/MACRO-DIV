-- ============================================================================
-- MACRODIV — isolamento das chaves MCR- (produto "macrodiv") das chaves WAS-
-- Execute este script no SQL Editor do Supabase (uma vez). É idempotente.
-- ============================================================================

-- 1) Coluna de escopo de produto na tabela existente (default 'was' preserva WAS-)
alter table public.online_licenses
  add column if not exists product_code text not null default 'was';

-- Nada de update em massa: chaves WAS- existentes permanecem com product_code='was'.
-- As chaves MCR- entram já com product_code='macrodiv' via issue_license_macrodiv.

-- índice de busca por produto + hash
create index if not exists online_licenses_product_key_idx
  on public.online_licenses (product_code, key_hash);

-- 2) Emissão de chave MCR- (admin / service_role apenas)
create or replace function public.issue_license_macrodiv(p_key_hash text, p_plan_code text)
returns jsonb
language plpgsql
security definer
set search_path to ''
as $function$
declare
    v_row public.online_licenses%rowtype;
    v_days integer;
    v_months integer;
begin
    if p_key_hash is null or p_key_hash !~ '^[0-9a-f]{64}$' then
        raise exception 'invalid_key_hash';
    end if;

    case p_plan_code
        when 'T7' then v_days := 7; v_months := 0;
        when 'M1' then v_days := 0; v_months := 1;
        when 'M3' then v_days := 0; v_months := 3;
        when 'M6' then v_days := 0; v_months := 6;
        when 'M12' then v_days := 0; v_months := 12;
        else raise exception 'invalid_plan';
    end case;

    insert into public.online_licenses
        (key_hash, plan_code, status, duration_days, duration_months, product_code)
    values
        (p_key_hash, p_plan_code, 'issued', v_days, v_months, 'macrodiv')
    returning * into v_row;

    return pg_catalog.jsonb_build_object(
        'id', v_row.id,
        'product_code', v_row.product_code,
        'plan_code', v_row.plan_code,
        'status', v_row.status,
        'issued_at', v_row.issued_at,
        'activated_at', v_row.activated_at,
        'expires_at', v_row.expires_at
    );
end;
$function$;

-- 3) Validação online (usada pelo app com a chave publishable) — SÓ MCR-
create or replace function public.validate_license_macrodiv(p_key_hash text, p_plan_code text)
returns jsonb
language plpgsql
security definer
set search_path to ''
as $function$
declare
    v_row public.online_licenses%rowtype;
    v_now timestamptz;
    v_valid boolean := false;
begin
    if p_key_hash is null or p_key_hash !~ '^[0-9a-f]{64}$' then
        return pg_catalog.jsonb_build_object('valid', false, 'status', 'invalid', 'server_now', pg_catalog.clock_timestamp());
    end if;
    if p_plan_code is null or p_plan_code not in ('T7','M1','M3','M6','M12') then
        return pg_catalog.jsonb_build_object('valid', false, 'status', 'invalid', 'server_now', pg_catalog.clock_timestamp());
    end if;

    select * into v_row
      from public.online_licenses
     where product_code = 'macrodiv'
       and key_hash = p_key_hash
     for update;

    v_now := pg_catalog.clock_timestamp();

    if not found then
        -- Chave WAS- ou inexistente: nunca revela qual dos dois.
        return pg_catalog.jsonb_build_object('valid', false, 'status', 'not_found', 'server_now', v_now);
    end if;
    if v_row.plan_code <> p_plan_code then
        return pg_catalog.jsonb_build_object('valid', false, 'status', 'invalid', 'server_now', v_now);
    end if;
    if v_row.status = 'revoked' then
        return pg_catalog.jsonb_build_object(
            'valid', false, 'status', 'revoked', 'plan_code', v_row.plan_code,
            'issued_at', v_row.issued_at, 'activated_at', v_row.activated_at,
            'expires_at', v_row.expires_at, 'server_now', v_now);
    end if;

    if v_row.status = 'issued' then
        v_row.activated_at := v_now;
        v_row.expires_at := case v_row.plan_code
            when 'T7' then v_now + pg_catalog.make_interval(days => v_row.duration_days)
            else ((v_now at time zone 'UTC') + pg_catalog.make_interval(months => v_row.duration_months)) at time zone 'UTC'
        end;
        v_row.status := 'active';
        v_row.updated_at := v_now;
    elsif v_row.status = 'active' and v_row.expires_at <= v_now then
        v_row.status := 'expired';
        v_row.updated_at := v_now;
    end if;

    if v_row.status = 'active' and v_row.expires_at > v_now then
        v_valid := true;
    end if;

    update public.online_licenses
       set status = v_row.status, activated_at = v_row.activated_at,
           expires_at = v_row.expires_at, last_validated_at = v_now,
           updated_at = v_row.updated_at
     where id = v_row.id;

    return pg_catalog.jsonb_build_object(
        'valid', v_valid, 'status', v_row.status, 'plan_code', v_row.plan_code,
        'issued_at', v_row.issued_at, 'activated_at', v_row.activated_at,
        'expires_at', v_row.expires_at, 'server_now', v_now);
end;
$function$;

-- 4) Revogação (admin / service_role apenas) — só chaves MCR-
create or replace function public.revoke_license_macrodiv(p_key_hash text)
returns jsonb
language plpgsql
security definer
set search_path to ''
as $function$
declare
    v_row public.online_licenses%rowtype;
begin
    update public.online_licenses
       set status = 'revoked', updated_at = pg_catalog.clock_timestamp()
     where product_code = 'macrodiv'
       and key_hash = p_key_hash
       and status in ('issued', 'active')
     returning * into v_row;

    if not found then
        return pg_catalog.jsonb_build_object('ok', false, 'status', 'not_found');
    end if;
    return pg_catalog.jsonb_build_object('ok', true, 'status', v_row.status);
end;
$function$;

-- 5) Permissões: o app valida com a chave PUBLISHABLE (anon), só a validação
--    MCR- fica exposta; emissão/revogação continuam service_role.
revoke all on function public.issue_license_macrodiv(text, text) from public, anon, authenticated;
revoke all on function public.revoke_license_macrodiv(text) from public, anon, authenticated;
revoke all on function public.validate_license_macrodiv(text, text) from public;
grant execute on function public.issue_license_macrodiv(text, text) to service_role;
grant execute on function public.revoke_license_macrodiv(text) to service_role;
grant execute on function public.validate_license_macrodiv(text, text) to anon, authenticated, service_role;
