-- Mentor access: extra report recipients and (opt-in) extra override senders, managed from the Karthik dashboard view.
create table if not exists anchorline.extra_emails (
  email text primary key,
  can_receive_report boolean not null default true,
  can_send_override boolean not null default false,
  added_at timestamptz default now()
);
alter table anchorline.extra_emails enable row level security;
grant all on anchorline.extra_emails to service_role;
