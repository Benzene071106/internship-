-- Team limits shared by several Gateways. Every Gateway applies this file at start-up; it changes nothing that exists.
CREATE TABLE IF NOT EXISTS gateway_tenants (
  tenant text PRIMARY KEY,
  day integer NOT NULL DEFAULT 0, used bigint NOT NULL DEFAULT 0,  -- tokens in this UTC day
  tokens float8, requests float8,                                  -- what is left of each per-minute allowance
  refilled float8 NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS gateway_running (
  id uuid PRIMARY KEY, gateway text NOT NULL, tenant text NOT NULL,
  parallel integer NOT NULL, charge bigint NOT NULL, started timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS gateway_running_tenant ON gateway_running (tenant);
CREATE TABLE IF NOT EXISTS gateway_alive (gateway text PRIMARY KEY, seen timestamptz NOT NULL);

-- The same rules, in the same order, as gateway/quota.py, app.py and rates.py. A NULL limit means no limit.
CREATE OR REPLACE FUNCTION gateway_admit(p_id uuid, p_gateway text, p_tenant text, p_parallel integer, p_charge bigint,
    p_budget bigint, p_inflight integer, p_tokens float8, p_requests float8, OUT refusal text, OUT wait integer)
LANGUAGE plpgsql AS $$
DECLARE
  t gateway_tenants;
  now_s float8;
  passed float8;
  active bigint;
  held numeric;
BEGIN
  -- This locks the tenant's row, so two Gateways cannot pass the same check at once. Read the clock after the wait.
  INSERT INTO gateway_tenants (tenant) VALUES (p_tenant)
    ON CONFLICT (tenant) DO UPDATE SET tenant = EXCLUDED.tenant RETURNING * INTO t;
  now_s := extract(epoch FROM clock_timestamp());
  IF floor(now_s / 86400) > t.day THEN
    t.day := floor(now_s / 86400);
    t.used := 0;
  END IF;
  passed := greatest(0, now_s - t.refilled);
  t.refilled := now_s;
  t.tokens := least(p_tokens, coalesce(t.tokens, p_tokens) + passed * p_tokens / 60);
  t.requests := least(p_requests, coalesce(t.requests, p_requests) + passed * p_requests / 60);
  -- A Gateway that has been silent for 15 seconds is gone, and so are its requests.
  SELECT coalesce(sum(r.parallel), 0), coalesce(sum(r.charge), 0) INTO active, held
    FROM gateway_running r JOIN gateway_alive a USING (gateway)
    WHERE r.tenant = p_tenant AND a.seen > clock_timestamp() - interval '15 seconds';
  IF t.used + held >= p_budget THEN
    refusal := 'budget';
    wait := greatest(1, ceil((t.day + 1) * 86400::float8 - now_s));
  ELSIF active + p_parallel > p_inflight THEN
    refusal := 'inflight';
  ELSIF t.tokens <= 0 OR t.requests <= 0 THEN
    refusal := 'rate';
    wait := greatest(1, ceil(-t.tokens * 60 / p_tokens), ceil(-t.requests * 60 / p_requests));
  ELSE
    t.tokens := t.tokens - p_charge;
    t.requests := t.requests - 1;
    INSERT INTO gateway_running (id, gateway, tenant, parallel, charge)
      VALUES (p_id, p_gateway, p_tenant, p_parallel, p_charge);
  END IF;
  UPDATE gateway_tenants SET day = t.day, used = t.used, tokens = t.tokens, requests = t.requests, refilled = t.refilled
    WHERE tenant = p_tenant;
END $$;

-- Replace what was charged at admission with what the request really used. A repeated call does nothing, except for
-- p_outage: a request admitted while the store was away has no row, and its use still counts.
CREATE OR REPLACE FUNCTION gateway_finish(p_id uuid, p_tenant text, p_used bigint, p_day integer, p_outage boolean)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  charged bigint;
  today integer := floor(extract(epoch FROM clock_timestamp()) / 86400);
BEGIN
  DELETE FROM gateway_running WHERE id = p_id RETURNING charge INTO charged;
  IF charged IS NULL THEN
    IF NOT p_outage THEN
      RETURN;
    END IF;
    charged := 0;
  END IF;
  INSERT INTO gateway_tenants (tenant) VALUES (p_tenant) ON CONFLICT (tenant) DO NOTHING;
  UPDATE gateway_tenants SET tokens = tokens + charged - p_used,
      used = CASE WHEN p_day < today THEN CASE WHEN day = today THEN used ELSE 0 END
                  WHEN day = today THEN used + p_used ELSE p_used END,
      day = today
    WHERE tenant = p_tenant;
END $$;

-- Say that this Gateway lives, tell the store which requests it really runs, and get today's use of every tenant.
CREATE OR REPLACE FUNCTION gateway_beat(p_gateway text, p_running uuid[], p_outage_ids uuid[], p_outage_tenants text[],
    p_outage_parallel integer[])
RETURNS TABLE (tenant text, used bigint) LANGUAGE plpgsql AS $$
#variable_conflict use_column
BEGIN
  INSERT INTO gateway_alive VALUES (p_gateway, clock_timestamp())
    ON CONFLICT (gateway) DO UPDATE SET seen = EXCLUDED.seen;
  INSERT INTO gateway_running (id, gateway, tenant, parallel, charge)
    SELECT o.id, p_gateway, o.tenant, o.parallel, 0 FROM unnest(p_outage_ids, p_outage_tenants, p_outage_parallel) o(id, tenant, parallel)
    ON CONFLICT (id) DO NOTHING;
  -- Left behind by an admission whose answer got lost.
  DELETE FROM gateway_running r WHERE r.gateway = p_gateway AND r.id <> ALL (p_running)
    AND r.started < clock_timestamp() - interval '30 seconds';
  DELETE FROM gateway_running r WHERE r.started < clock_timestamp() - interval '1 day';
  DELETE FROM gateway_alive a WHERE a.seen < clock_timestamp() - interval '1 day';
  RETURN QUERY SELECT t.tenant, t.used FROM gateway_tenants t
    WHERE t.day = floor(extract(epoch FROM clock_timestamp()) / 86400);
END $$;
