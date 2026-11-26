-- Road Hazard Safety System — Supabase PostgreSQL Schema & RLS Policies
-- Run this in your Supabase SQL Editor when connecting to a live Supabase project.

create extension if not exists pgcrypto;

-- 1. Authority Records
create table if not exists public.authority_records (
    authority_id text primary key,
    department_name text not null,
    jurisdiction_area text not null,
    official_contact_email text not null,
    department_type text not null,
    center_lat double precision not null default 21.2514,
    center_lng double precision not null default 81.6296,
    active_status boolean not null default true,
    created_at timestamptz not null default now()
);

-- 2. Application Users (Role-Based Access Control)
create table if not exists public.app_users (
    user_id text primary key,
    name text not null,
    email text unique not null,
    password_hash text not null,
    role text not null check (role in ('citizen', 'authority', 'admin')),
    authority_id text references public.authority_records(authority_id) on delete set null,
    created_at timestamptz not null default now()
);

-- 3. Hazard Reports
create table if not exists public.hazard_reports (
    report_id text primary key,
    image_url text not null,
    annotated_image_url text,
    ai_detections jsonb not null default '[]'::jsonb,
    ai_confidence double precision not null default 0.0,
    latitude double precision not null check (latitude between -90 and 90),
    longitude double precision not null check (longitude between -180 and 180),
    gps_accuracy_m double precision,
    gps_timestamp timestamptz,
    address text not null default '',
    hazard_type text not null check (hazard_type in (
        'Pothole',
        'Broken Road',
        'Waterlogging',
        'Road Damage',
        'Dangerous Obstruction',
        'Other Road Hazard'
    )),
    severity text not null check (severity in ('Low', 'Medium', 'High', 'Critical')),
    description text not null default '',
    created_at timestamptz not null default now(),
    reporter_id text,
    reporter_name text not null default 'Citizen Reporter',
    reporter_email text,
    status text not null default 'Pending' check (status in (
        'Pending',
        'Verified',
        'Assigned',
        'In Progress',
        'Resolved',
        'Rejected'
    )),
    assigned_authority text references public.authority_records(authority_id) on delete set null,
    repaired_at timestamptz
);

create index if not exists idx_hazard_reports_status on public.hazard_reports(status);
create index if not exists idx_hazard_reports_severity on public.hazard_reports(severity);
create index if not exists idx_hazard_reports_coords on public.hazard_reports(latitude, longitude);
create index if not exists idx_hazard_reports_reporter on public.hazard_reports(reporter_id);

-- 4. Notification Records
create table if not exists public.notification_records (
    notification_id text primary key,
    report_id text not null references public.hazard_reports(report_id) on delete cascade,
    recipient text not null,
    notification_type text not null,
    delivery_status text not null,
    subject text not null default '',
    message text not null default '',
    created_at timestamptz not null default now()
);

-- 5. Repair Updates
create table if not exists public.repair_updates (
    update_id text primary key,
    report_id text not null references public.hazard_reports(report_id) on delete cascade,
    authority_id text references public.authority_records(authority_id) on delete set null,
    status text not null check (status in (
        'Pending',
        'Verified',
        'Assigned',
        'In Progress',
        'Resolved',
        'Rejected'
    )),
    remarks text not null default '',
    updated_by text not null default 'System',
    updated_at timestamptz not null default now()
);

-- Row Level Security (RLS)
alter table public.authority_records enable row level security;
alter table public.app_users enable row level security;
alter table public.hazard_reports enable row level security;
alter table public.notification_records enable row level security;
alter table public.repair_updates enable row level security;

-- Public read access for hazard reports, repair timelines, and active authorities
drop policy if exists "Public can view hazard reports" on public.hazard_reports;
create policy "Public can view hazard reports"
    on public.hazard_reports for select
    using (true);

drop policy if exists "Citizens can insert new pending reports" on public.hazard_reports;
create policy "Citizens can insert new pending reports"
    on public.hazard_reports for insert
    with check (status = 'Pending');

-- NOTE: Updates to status/assigned_authority/repaired_at are restricted to service_role
-- (enforced by our FastAPI backend after verifying authority JWT) or authenticated authority users.
drop policy if exists "Public can view repair updates" on public.repair_updates;
create policy "Public can view repair updates"
    on public.repair_updates for select
    using (true);

drop policy if exists "Public can view active authorities" on public.authority_records;
create policy "Public can view active authorities"
    on public.authority_records for select
    using (active_status = true);

-- Notification records and app_users are restricted to backend service_role only (no public select policy).

-- Supabase Storage bucket setup for hazard photos
insert into storage.buckets (id, name, public)
values ('hazard-photos', 'hazard-photos', true)
on conflict (id) do nothing;

drop policy if exists "Public read access for hazard photos" on storage.objects;
create policy "Public read access for hazard photos"
    on storage.objects for select
    using (bucket_id = 'hazard-photos');
