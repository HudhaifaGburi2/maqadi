-- Maqadi schema. Tables are owned by the migration role. The application connects as
-- maqadi_app, which cannot bypass row-level security and has no direct write access to
-- membership tables: joining, leaving and inviting go through the functions below.

create function current_uid() returns bigint language sql stable as
$$ select nullif(current_setting('app.user_id', true), '')::bigint $$;

create table users (
    id bigint primary key,                      -- permanent Telegram ID
    name text not null check (length(name) between 1 and 80),
    editing_item uuid,
    editing_until timestamptz,
    created_at timestamptz not null default now()
);

create table families (
    id uuid primary key default gen_random_uuid(),
    owner_id bigint not null unique references users(id) on delete cascade,
    member_limit int not null default 3 check (member_limit >= 1),
    created_at timestamptz not null default now()
);

create table family_members (
    user_id bigint primary key references users(id) on delete cascade,  -- one family per person
    family_id uuid not null references families(id) on delete cascade,
    role text not null check (role in ('owner', 'member')),
    joined_at timestamptz not null default now()
);
create index on family_members (family_id);

create table lists (
    id uuid primary key default gen_random_uuid(),
    family_id uuid not null references families(id) on delete cascade,
    name text not null,
    created_at timestamptz not null default now()
);
create index on lists (family_id);

create table list_members (
    list_id uuid not null references lists(id) on delete cascade,
    user_id bigint not null references users(id) on delete cascade,
    primary key (list_id, user_id)
);
create index on list_members (user_id);

create table items (
    id uuid primary key default gen_random_uuid(),
    list_id uuid not null references lists(id) on delete cascade,
    name_enc bytea not null,
    name_key bytea not null,                    -- keyed hash, used only to spot duplicates
    note_enc bytea,
    quantity numeric(10, 3) check (quantity > 0),
    unit text,
    section text not null default 'other',
    urgent boolean not null default false,
    uncertain boolean not null default false,
    status text not null default 'needed'
        check (status in ('needed', 'bought', 'unavailable', 'removed')),
    added_by bigint references users(id) on delete set null,
    bought_by bigint references users(id) on delete set null,
    source_job bigint,
    created_at timestamptz not null default clock_timestamp(),  -- keeps spoken order
    closed_at timestamptz
);
create index on items (list_id, status);
create index on items (source_job);

create table invites (
    id uuid primary key default gen_random_uuid(),
    family_id uuid not null references families(id) on delete cascade,
    token_hash bytea not null unique,
    reserved_username text,
    created_by bigint not null references users(id) on delete cascade,
    status text not null default 'open' check (status in ('open', 'accepted', 'done', 'cancelled')),
    accepted_by bigint references users(id) on delete cascade,
    expires_at timestamptz not null
);

create table settings (
    user_id bigint primary key references users(id) on delete cascade,
    group_minutes int not null default 5 check (group_minutes in (0, 5, 15, 30, 60)),
    daily_hour int check (daily_hour between 0 and 23),     -- if set: one message a day
    quiet_start int default 23 check (quiet_start between 0 and 23),
    quiet_end int default 7 check (quiet_end between 0 and 23),
    urgent_ignores_quiet boolean not null default false,
    show_names boolean not null default false,
    tell_bought boolean not null default true,
    check ((quiet_start is null) = (quiet_end is null))
);

create table sessions (                         -- only for the optional PWA
    token_hash bytea primary key,
    id uuid not null unique default gen_random_uuid(),
    user_id bigint not null references users(id) on delete cascade,
    device text not null,
    created_at timestamptz not null default now(),
    last_used timestamptz not null default now()
);
create index on sessions (user_id);

create table login_requests (
    token_hash bytea primary key,               -- opened in the bot
    browser_hash bytea not null,                -- known only to the browser that asked
    number int not null,
    choices int[] not null,
    device text not null,
    user_id bigint references users(id) on delete cascade,
    expires_at timestamptz not null default now() + interval '2 minutes'
);

-- Work tables. They hold IDs and encrypted payloads only, never readable content.
create table seen_updates (id bigint primary key, at timestamptz not null default now());

create table jobs (
    id bigint generated always as identity primary key,
    payload bytea not null,
    attempts int not null default 0,
    run_at timestamptz not null default now(),
    created_at timestamptz not null default now()
);
create index on jobs (run_at);

create table notify_queue (
    user_id bigint not null references users(id) on delete cascade,
    item_id uuid not null references items(id) on delete cascade,
    kind text not null check (kind in ('new', 'closed')),
    urgent boolean not null default false,
    due_at timestamptz not null,
    primary key (user_id, item_id, kind)
);
create index on notify_queue (due_at);

create table usage (
    user_id bigint not null references users(id) on delete cascade,
    kind text not null,
    bucket timestamptz not null,
    n int not null default 1,
    primary key (user_id, kind, bucket)
);

create table audit_log (
    id bigint generated always as identity primary key,
    family_id uuid,
    user_id bigint,
    event text not null,
    at timestamptz not null default now()
);

-- Row-level security ---------------------------------------------------------------------

create function my_family() returns uuid language sql stable security definer
set search_path = public, pg_temp as
$$ select family_id from family_members where user_id = current_uid() $$;

create function my_lists() returns setof uuid language sql stable security definer
set search_path = public, pg_temp as
$$ select list_id from list_members where user_id = current_uid() $$;

create function my_people() returns setof bigint language sql stable security definer
set search_path = public, pg_temp as
$$ select user_id from family_members where family_id = my_family()
   union select current_uid() $$;

alter table users enable row level security;
alter table families enable row level security;
alter table family_members enable row level security;
alter table lists enable row level security;
alter table list_members enable row level security;
alter table items enable row level security;
alter table invites enable row level security;
alter table settings enable row level security;
alter table audit_log enable row level security;
alter table sessions enable row level security;

create policy p on users for select using (id in (select my_people()));
create policy p_ins on users for insert with check (id = current_uid());
create policy p_upd on users for update using (id = current_uid());
create policy p on families for select using (id = my_family());
create policy p on family_members for select using (family_id = my_family());
create policy p on lists for select using (id in (select my_lists()));
create policy p on list_members for select using (list_id in (select my_lists()));
create policy p on items for select using (list_id in (select my_lists()));
create policy p_ins on items for insert
    with check (list_id in (select my_lists()) and added_by = current_uid());
create policy p_upd on items for update using (list_id in (select my_lists()));
create policy p on settings using (user_id = current_uid());
create policy p on sessions using (user_id = current_uid());

create function session_owner(p_hash bytea) returns bigint language sql security definer
set search_path = public, pg_temp as $$
    update sessions set last_used = now()
    where token_hash = p_hash and created_at > now() - interval '30 days'
    returning user_id;
$$;

-- Membership -----------------------------------------------------------------------------

create function create_family() returns uuid language plpgsql security definer
set search_path = public, pg_temp as $$
declare fam uuid; lst uuid;
begin
    if my_family() is not null then raise exception 'already_in_family'; end if;
    insert into families (owner_id) values (current_uid()) returning id into fam;
    insert into family_members values (current_uid(), fam, 'owner', now());
    insert into lists (family_id, name) values (fam, 'main') returning id into lst;
    insert into list_members values (lst, current_uid());
    insert into audit_log (family_id, user_id, event) values (fam, current_uid(), 'family_created');
    return fam;
end $$;

create function create_invite(p_hash bytea, p_username text) returns void language plpgsql
security definer set search_path = public, pg_temp as $$
declare fam families;
begin
    select * into fam from families where owner_id = current_uid() for update;
    if not found then raise exception 'not_owner'; end if;
    if (select count(*) from family_members where family_id = fam.id) >= fam.member_limit then
        raise exception 'family_full';
    end if;
    update invites set status = 'cancelled' where family_id = fam.id and status = 'open';
    insert into invites (family_id, token_hash, reserved_username, created_by, expires_at)
    values (fam.id, p_hash, lower(nullif(p_username, '')), current_uid(), now() + interval '10 minutes');
end $$;

-- An invite can be seen or accepted only by someone who holds the secret code.
create function preview_invite(p_hash bytea, p_username text) returns text language plpgsql
security definer set search_path = public, pg_temp as $$
declare inv invites;
begin
    select * into inv from invites
    where token_hash = p_hash and status = 'open' and expires_at > now();
    if not found or inv.created_by = current_uid()
       or (inv.reserved_username is not null
           and inv.reserved_username is distinct from lower(p_username)) then
        raise exception 'invite_invalid';
    end if;
    if my_family() is not null then raise exception 'already_in_family'; end if;
    return (select name from users where id = inv.created_by);
end $$;

create function accept_invite(p_hash bytea, p_username text)
returns table (invite_id uuid, owner_id bigint) language plpgsql security definer
set search_path = public, pg_temp as $$
begin
    perform preview_invite(p_hash, p_username);
    return query
        update invites i
        set status = 'accepted', accepted_by = current_uid(), expires_at = now() + interval '24 hours'
        where i.token_hash = p_hash and i.status = 'open'
        returning i.id, i.created_by;
    if not found then raise exception 'invite_invalid'; end if;
end $$;

create function answer_invite(p_id uuid, p_confirm boolean) returns bigint language plpgsql
security definer set search_path = public, pg_temp as $$
declare inv invites; fam families;
begin
    select * into fam from families where owner_id = current_uid() for update;
    select * into inv from invites
    where id = p_id and family_id = fam.id and status = 'accepted' and expires_at > now()
    for update;
    if not found then raise exception 'invite_invalid'; end if;
    if not p_confirm then
        update invites set status = 'cancelled' where id = p_id;
        return inv.accepted_by;
    end if;
    if (select count(*) from family_members where family_id = fam.id) >= fam.member_limit then
        raise exception 'family_full';
    end if;
    if exists (select 1 from family_members where user_id = inv.accepted_by) then
        raise exception 'already_in_family';
    end if;
    insert into family_members values (inv.accepted_by, fam.id, 'member', now());
    insert into list_members select id, inv.accepted_by from lists where family_id = fam.id;
    update invites set status = 'done' where id = p_id;
    insert into audit_log (family_id, user_id, event) values (fam.id, inv.accepted_by, 'joined');
    return inv.accepted_by;
end $$;

-- A member leaves, or the owner removes them. Their items stay without their name.
create function remove_member(p_user bigint) returns void language plpgsql security definer
set search_path = public, pg_temp as $$
declare fam uuid := my_family(); is_owner boolean;
begin
    select exists (select 1 from families where id = fam and owner_id = current_uid()) into is_owner;
    if fam is null or (p_user <> current_uid() and not is_owner)
       or exists (select 1 from families where id = fam and owner_id = p_user) then
        raise exception 'not_allowed';
    end if;
    delete from family_members where user_id = p_user and family_id = fam;
    if not found then raise exception 'not_allowed'; end if;
    delete from list_members where user_id = p_user;
    delete from sessions where user_id = p_user;
    delete from notify_queue where user_id = p_user;
    update items set added_by = null
        where added_by = p_user and list_id in (select id from lists where family_id = fam);
    update items set bought_by = null
        where bought_by = p_user and list_id in (select id from lists where family_id = fam);
    insert into audit_log (family_id, user_id, event) values (fam, p_user, 'left');
end $$;

-- Deletes the caller's account. If they own a family, the whole family goes with it.
create function delete_me() returns void language sql security definer
set search_path = public, pg_temp as $$
    delete from audit_log where user_id = current_uid() or family_id in
        (select id from families where owner_id = current_uid());
    delete from families where owner_id = current_uid();  -- first, so its items go with it
    delete from users where id = current_uid();
$$;

-- Notifications --------------------------------------------------------------------------

create function queue_new(p_item uuid) returns void language sql security definer
set search_path = public, pg_temp as $$
    insert into notify_queue (user_id, item_id, kind, urgent, due_at)
    select m.user_id, i.id, 'new', i.urgent,
           case when i.urgent then now()
                else now() + make_interval(mins => coalesce(s.group_minutes, 5)) end
    from items i join list_members m using (list_id)
    left join settings s on s.user_id = m.user_id
    where i.id = p_item and i.list_id in (select my_lists()) and m.user_id <> current_uid()
    on conflict (user_id, item_id, kind) do update
        set urgent = excluded.urgent, due_at = least(notify_queue.due_at, excluded.due_at);
$$;

create function queue_closed(p_item uuid) returns void language sql security definer
set search_path = public, pg_temp as $$
    insert into notify_queue (user_id, item_id, kind, due_at)
    select i.added_by, i.id, 'closed', now() + make_interval(mins => coalesce(s.group_minutes, 5))
    from items i join list_members m on m.list_id = i.list_id and m.user_id = i.added_by
    left join settings s on s.user_id = i.added_by
    where i.id = p_item and i.list_id in (select my_lists())
      and i.added_by <> current_uid() and coalesce(s.tell_bought, true)
    on conflict (user_id, item_id, kind) do nothing;
$$;

create function cleanup(p_item_days int) returns void language sql security definer
set search_path = public, pg_temp as $$
    delete from items where status <> 'needed' and closed_at < now() - make_interval(days => p_item_days);
    delete from invites where expires_at < now() - interval '24 hours';
    delete from sessions where created_at < now() - interval '30 days';
    delete from login_requests where expires_at < now();
    delete from seen_updates where at < now() - interval '7 days';
    delete from jobs where created_at < now() - interval '1 day';
    delete from usage where bucket < now() - interval '2 days';
    delete from audit_log where at < now() - interval '90 days';
$$;

-- Permissions ----------------------------------------------------------------------------

revoke all on all functions in schema public from public;
grant usage on schema public to maqadi_app;
grant execute on all functions in schema public to maqadi_app;
grant select, insert on users to maqadi_app;
grant update (name, editing_item, editing_until) on users to maqadi_app;
grant select on families, family_members, lists, list_members to maqadi_app;
grant select, insert on items to maqadi_app;
grant update (name_enc, name_key, note_enc, quantity, unit, section, urgent, uncertain,
              status, bought_by, closed_at) on items to maqadi_app;
grant select, insert, update on settings to maqadi_app;
grant select, insert, update, delete on seen_updates, jobs, notify_queue, usage, sessions,
    login_requests to maqadi_app;
