create table if not exists organizations (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  organization_type text,
  phone text,
  details text,
  subjects_offered text[] not null default array['Math', 'English'],
  current_month text not null default 'May-26',
  subscription_status text not null default 'trialing',
  trial_start timestamptz not null default now(),
  trial_end timestamptz not null default now() + interval '14 days',
  stripe_customer_id text,
  stripe_subscription_id text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);


create table if not exists app_users (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null references organizations(id) on delete cascade,
  email text not null,
  display_name text,
  role text not null default 'Office Assistant' check (role in ('Owner', 'Admin', 'Office Manager', 'Office Assistant', 'Staff')),
  active boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (organization_id, email)
);

create table if not exists students (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null references organizations(id) on delete cascade,
  number integer,
  student_name text not null,
  parent_guardian text,
  status text not null default 'C' check (status in ('C', 'D')),
  enrol_date date,
  subjects text[] not null default '{}',
  rate_type text,
  std_monthly_fee numeric(10, 2) not null default 0,
  payment_method text,
  phone text,
  email text,
  siblings text,
  notes text,
  last_modification text,
  deleted_at timestamptz,
  deleted_by text,
  delete_reason text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table if not exists payments (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null references organizations(id) on delete cascade,
  student_id uuid not null references students(id) on delete cascade,
  month_label text not null,
  amount numeric(10, 2) not null default 0,
  payment_verified boolean not null default false,
  payment_source text,
  transaction_reference text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (student_id, month_label)
);

create table if not exists student_status_changes (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null references organizations(id) on delete cascade,
  student_id uuid not null references students(id) on delete cascade,
  previous_status text not null,
  new_status text not null,
  changed_at timestamptz not null default now(),
  changed_month text not null,
  notes text
);

create table if not exists student_schedules (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null references organizations(id) on delete cascade,
  student_id uuid not null references students(id) on delete cascade,
  weekday text not null check (weekday in ('Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday')),
  start_time time not null,
  end_time time not null,
  active boolean not null default true,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table if not exists audit_logs (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid references organizations(id) on delete cascade,
  entity_type text not null,
  entity_id text,
  action text not null,
  actor_email text,
  summary text,
  before_json jsonb,
  after_json jsonb,
  created_at timestamptz not null default now()
);

create table if not exists staff_members (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null references organizations(id) on delete cascade,
  staff_name text not null,
  role_title text,
  subject text,
  phone text,
  email text,
  hourly_rate numeric(10, 2) not null default 0,
  pin text,
  active boolean not null default true,
  notes text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table if not exists staff_schedules (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null references organizations(id) on delete cascade,
  staff_id uuid not null references staff_members(id) on delete cascade,
  weekday text not null,
  shift_type text not null default 'Work',
  start_time text,
  end_time text,
  location text,
  notes text,
  published boolean not null default false,
  updated_at timestamptz not null default now(),
  unique (staff_id, weekday)
);

create table if not exists staff_shift_punches (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null references organizations(id) on delete cascade,
  staff_id uuid not null references staff_members(id) on delete cascade,
  punch_date date not null default current_date,
  clock_in text,
  clock_out text,
  duration_hours numeric(10, 2) not null default 0,
  source text,
  notes text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table if not exists rates (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null references organizations(id) on delete cascade,
  subject text not null,
  rate_type text not null,
  monthly_fee numeric(10, 2) not null default 0,
  description text,
  created_at timestamptz not null default now(),
  unique (organization_id, subject, rate_type)
);

create table if not exists payer_aliases (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null references organizations(id) on delete cascade,
  student_id uuid not null references students(id) on delete cascade,
  alias text not null,
  source text,
  created_at timestamptz not null default now(),
  unique (student_id, alias)
);

create table if not exists payment_imports (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid not null references organizations(id) on delete cascade,
  file_name text,
  source text,
  imported_by uuid,
  created_at timestamptz not null default now()
);

create table if not exists payment_import_rows (
  id uuid primary key default gen_random_uuid(),
  import_id uuid references payment_imports(id) on delete cascade,
  organization_id uuid not null references organizations(id) on delete cascade,
  student_id uuid references students(id) on delete set null,
  transaction_date date,
  description text,
  amount numeric(10, 2) not null default 0,
  source text,
  month_label text,
  match_score integer not null default 0,
  match_status text not null default 'review',
  notes text,
  applied_at timestamptz
);

create table if not exists discount_codes (
  id uuid primary key default gen_random_uuid(),
  organization_id uuid references organizations(id) on delete cascade,
  code text not null,
  description text,
  percent_off numeric(6, 2) not null default 0,
  amount_off numeric(10, 2) not null default 0,
  active boolean not null default true,
  created_at timestamptz not null default now(),
  unique (organization_id, code)
);

create index if not exists students_org_status_idx on students(organization_id, status);
create index if not exists students_org_deleted_idx on students(organization_id, deleted_at);
create index if not exists payments_org_month_idx on payments(organization_id, month_label);
create index if not exists status_changes_org_month_idx on student_status_changes(organization_id, changed_month);
create index if not exists student_schedules_org_student_idx on student_schedules(organization_id, student_id);
create index if not exists audit_logs_org_created_idx on audit_logs(organization_id, created_at desc);
create index if not exists staff_members_org_active_idx on staff_members(organization_id, active);
create index if not exists staff_schedules_org_staff_idx on staff_schedules(organization_id, staff_id);
create index if not exists staff_punches_org_date_idx on staff_shift_punches(organization_id, punch_date);
create index if not exists app_users_org_email_idx on app_users(organization_id, lower(email));

CREATE TABLE IF NOT EXISTS branches (
    id uuid primary key default gen_random_uuid(),
    organization_id uuid not null references organizations(id) on delete cascade,
    name text not null,
    slug text not null,
    code text,
    settings jsonb,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS slug text;
ALTER TABLE branches ADD COLUMN IF NOT EXISTS slug text;
ALTER TABLE branches ADD COLUMN IF NOT EXISTS code text;
ALTER TABLE branches ADD COLUMN IF NOT EXISTS settings jsonb;
CREATE UNIQUE INDEX IF NOT EXISTS idx_branches_org_slug ON branches(organization_id, slug);
CREATE TABLE IF NOT EXISTS app_meta (
    key text primary key,
    value text not null
);
ALTER TABLE staff_members ADD COLUMN IF NOT EXISTS pin_hash text;
ALTER TABLE staff_members ADD COLUMN IF NOT EXISTS password_hash text;
ALTER TABLE staff_members ADD COLUMN IF NOT EXISTS role varchar(50) not null default 'staff';
ALTER TABLE staff_members ADD COLUMN IF NOT EXISTS avatar_initials varchar(5) not null default 'ST';
ALTER TABLE staff_members ADD COLUMN IF NOT EXISTS avatar_color varchar(10) not null default '#6366f1';
ALTER TABLE staff_members ADD COLUMN IF NOT EXISTS expo_push_token text;
ALTER TABLE staff_members ADD COLUMN IF NOT EXISTS notifications_last_checked_at timestamptz;
ALTER TABLE staff_schedules ADD COLUMN IF NOT EXISTS week_start varchar(10) not null default '2026-05-26';
ALTER TABLE staff_schedules ADD COLUMN IF NOT EXISTS acknowledged boolean not null default false;
ALTER TABLE staff_schedules DROP CONSTRAINT IF EXISTS staff_schedules_staff_id_weekday_key;
CREATE TABLE IF NOT EXISTS time_off_requests (
    id uuid primary key default gen_random_uuid(),
    organization_id uuid not null references organizations(id) on delete cascade,
    staff_id uuid not null references staff_members(id) on delete cascade,
    start_date date not null,
    end_date date not null,
    reason text not null,
    status varchar(20) not null default 'pending',
    submitted_at timestamptz not null default now(),
    approval_token text,
    approval_token_expires_at timestamptz,
    reminder_sent_at timestamptz,
    decided_at timestamptz
);
CREATE TABLE IF NOT EXISTS shift_swap_requests (
    id uuid primary key default gen_random_uuid(),
    organization_id uuid not null references organizations(id) on delete cascade,
    requester_id uuid not null references staff_members(id) on delete cascade,
    shift_date date not null,
    reason text not null,
    status varchar(20) not null default 'open',
    claimed_by_id uuid references staff_members(id),
    posted_at timestamptz not null default now()
);
CREATE TABLE IF NOT EXISTS announcements (
    id uuid primary key default gen_random_uuid(),
    organization_id uuid not null references organizations(id) on delete cascade,
    title text not null,
    body text not null,
    date text not null,
    priority varchar(20) not null default 'normal',
    active boolean not null default true,
    created_at timestamptz not null default now(),
    source_id text
);
CREATE TABLE IF NOT EXISTS monthly_expenses (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    organization_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    month_label VARCHAR(10) NOT NULL,
    rent_expense NUMERIC(10, 2) DEFAULT 0.00,
    royalty_expense NUMERIC(10, 2) DEFAULT 0.00,
    utilities_expense NUMERIC(10, 2) DEFAULT 0.00,
    misc_expense NUMERIC(10, 2) DEFAULT 0.00,
    misc_details TEXT,
    created_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE(organization_id, month_label)
);
ALTER TABLE monthly_expenses ADD COLUMN IF NOT EXISTS utilities_expense NUMERIC(10, 2) DEFAULT 0.00;
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS operating_start time DEFAULT '15:00';
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS operating_end time DEFAULT '20:00';
ALTER TABLE organizations ADD COLUMN IF NOT EXISTS support_email text DEFAULT 'support@smp.edu';
ALTER TABLE students ADD COLUMN IF NOT EXISTS branch_id uuid REFERENCES branches(id) ON DELETE CASCADE;
ALTER TABLE payments ADD COLUMN IF NOT EXISTS branch_id uuid REFERENCES branches(id) ON DELETE CASCADE;
ALTER TABLE student_status_changes ADD COLUMN IF NOT EXISTS branch_id uuid REFERENCES branches(id) ON DELETE CASCADE;
ALTER TABLE audit_logs ADD COLUMN IF NOT EXISTS branch_id uuid REFERENCES branches(id) ON DELETE CASCADE;
ALTER TABLE app_users ADD COLUMN IF NOT EXISTS branch_id uuid REFERENCES branches(id) ON DELETE CASCADE;
ALTER TABLE staff_members ADD COLUMN IF NOT EXISTS branch_id uuid REFERENCES branches(id) ON DELETE CASCADE;
ALTER TABLE staff_schedules ADD COLUMN IF NOT EXISTS branch_id uuid REFERENCES branches(id) ON DELETE CASCADE;
ALTER TABLE staff_shift_punches ADD COLUMN IF NOT EXISTS branch_id uuid REFERENCES branches(id) ON DELETE CASCADE;
ALTER TABLE time_off_requests ADD COLUMN IF NOT EXISTS branch_id uuid REFERENCES branches(id) ON DELETE CASCADE;
ALTER TABLE shift_swap_requests ADD COLUMN IF NOT EXISTS branch_id uuid REFERENCES branches(id) ON DELETE CASCADE;
ALTER TABLE announcements ADD COLUMN IF NOT EXISTS branch_id uuid REFERENCES branches(id) ON DELETE CASCADE;
