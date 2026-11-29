-- HamsterKombat Casino 3.0 — FULL WORLD WIPE / SEASON 1 RESET
-- Execute in Supabase SQL Editor after running db/schema.sql.
-- NOTE: Server channel/role settings in public.guild_settings are preserved by default.

begin;

-- 1. Drop retired Easter 2026 event state table
drop table if exists public.easter_guild_states cascade;

-- 2. Wipe all player profiles, houses, battle pass progress, clans, lottery & market events
truncate table
    public.users,
    public.house_states,
    public.battle_pass_states,
    public.clans,
    public.lottery,
    public.market_guild_states
restart identity cascade;

-- 3. Reset progressive jackpots to fresh Season 1 baseline
insert into public.lottery_jackpot (id, jackpot, updated_at)
values (1, 10000, timezone('utc', now()))
on conflict (id) do update
set jackpot = 10000,
    updated_at = timezone('utc', now());

insert into public.slots_jackpot (id, jackpot, updated_at)
values (1, 50000, timezone('utc', now()))
on conflict (id) do update
set jackpot = 50000,
    updated_at = timezone('utc', now());

-- Optional: Uncomment the line below ONLY if you also want to wipe server channel/role configs:
-- truncate table public.guild_settings;

commit;
