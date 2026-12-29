-- "I am at the shop, do you need anything?"
-- The house is asked at once, and the shopper then hears about new items immediately.

alter table users add column shopping_until timestamptz;
grant update (shopping_until) on users to maqadi_app;

create table asks (
    id uuid primary key default gen_random_uuid(),
    shopper bigint not null references users(id) on delete cascade,
    created_at timestamptz not null default now()
);

create table ask_people (
    ask_id uuid not null references asks(id) on delete cascade,
    user_id bigint not null references users(id) on delete cascade,
    answered boolean not null default false,
    reminded boolean not null default false,
    primary key (ask_id, user_id)
);
create index on ask_people (user_id);

-- No policies: these tables are reachable only through the functions below.
alter table asks enable row level security;
alter table ask_people enable row level security;

create function start_ask() returns table (ask_id uuid, person bigint) language plpgsql
security definer set search_path = public, pg_temp as $$
declare new_ask uuid;
begin
    if my_family() is null then raise exception 'not_allowed'; end if;
    delete from asks where shopper = current_uid();
    insert into asks (shopper) values (current_uid()) returning id into new_ask;
    insert into ask_people (ask_id, user_id)
        select new_ask, m.user_id from family_members m
        where m.family_id = my_family() and m.user_id <> current_uid();
    update users set shopping_until = now() + interval '1 hour' where id = current_uid();
    return query select p.ask_id, p.user_id from ask_people p where p.ask_id = new_ask;
end $$;

-- "No, thanks". Returns the shopper once, so repeated taps do not repeat the message.
create function answer_ask(p_ask uuid) returns bigint language sql security definer
set search_path = public, pg_temp as $$
    update ask_people p set answered = true from asks a
    where a.id = p.ask_id and p.ask_id = p_ask and p.user_id = current_uid() and not p.answered
      and a.shopper in (select my_people())
    returning a.shopper;
$$;

create function finish_shopping() returns void language sql security definer
set search_path = public, pg_temp as $$
    delete from asks where shopper = current_uid();
    update users set shopping_until = null where id = current_uid();
$$;

-- One reminder, five minutes later, for people who neither answered nor added anything.
create function take_reminders() returns table (ask_id uuid, person bigint, shopper_name text)
language sql security definer set search_path = public, pg_temp as $$
    update ask_people p set reminded = true from asks a join users u on u.id = a.shopper
    where a.id = p.ask_id and not p.answered and not p.reminded
      and a.created_at <= now() - interval '5 minutes' and u.shopping_until > now()
      and exists (select 1 from family_members x join family_members y using (family_id)
                  where x.user_id = p.user_id and y.user_id = a.shopper)
    returning p.ask_id, p.user_id, u.name;
$$;

create or replace function queue_new(p_item uuid) returns void language sql security definer
set search_path = public, pg_temp as $$
    update ask_people set answered = true
        where user_id = current_uid() and p_item in (select id from items where added_by = current_uid());
    insert into notify_queue (user_id, item_id, kind, urgent, due_at)
    select m.user_id, i.id, 'new', i.urgent,
           case when i.urgent or u.shopping_until > now() then now()
                else now() + make_interval(mins => coalesce(s.group_minutes, 5)) end
    from items i join list_members m using (list_id) join users u on u.id = m.user_id
    left join settings s on s.user_id = m.user_id
    where i.id = p_item and i.list_id in (select my_lists()) and m.user_id <> current_uid()
    on conflict (user_id, item_id, kind) do update
        set urgent = excluded.urgent, due_at = least(notify_queue.due_at, excluded.due_at);
$$;

revoke all on function start_ask(), answer_ask(uuid), finish_shopping(), take_reminders() from public;
grant execute on function start_ask(), answer_ask(uuid), finish_shopping(), take_reminders()
    to maqadi_app;
