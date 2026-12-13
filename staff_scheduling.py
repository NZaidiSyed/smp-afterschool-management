"""Database-backed schedule drafts, recurring availability, swaps and in-app inbox."""
import calendar
import json
import uuid
from datetime import date, datetime, timedelta, timezone


class SchedulingError(ValueError):
    status = 400


class SchedulingConflict(SchedulingError):
    status = 409


class SchedulingDenied(SchedulingError):
    status = 403


def monday(value):
    day = date.fromisoformat(str(value))
    if day.weekday() != 0:
        raise SchedulingError('Choose a Monday as the week start')
    return day.isoformat()


def minutes(value):
    try:
        hour, minute = map(int, str(value).split(':'))
    except (ValueError, TypeError):
        raise SchedulingError('Use a valid HH:MM time')
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise SchedulingError('Use a valid HH:MM time')
    return hour*60+minute


def month_bounds_and_weeks(value):
    """Return (month_str, first_day, last_day, [overlapping_mondays]) for YYYY-MM."""
    text = str(value or '').strip()
    if not text:
        today = date.today()
        text = f'{today.year:04d}-{today.month:02d}'
    try:
        year_s, month_s = text.split('-')
        year, month = int(year_s), int(month_s)
        _, last_num = calendar.monthrange(year, month)
    except (ValueError, TypeError):
        raise SchedulingError('Use a valid YYYY-MM month')
    first_day = date(year, month, 1)
    last_day = date(year, month, last_num)
    cur = first_day - timedelta(days=first_day.weekday())
    last_mon = last_day - timedelta(days=last_day.weekday())
    mondays = []
    while cur <= last_mon:
        mondays.append(cur.isoformat())
        cur += timedelta(days=7)
    return f'{year:04d}-{month:02d}', first_day, last_day, mondays


def _ics_escape(value):
    return (
        str(value or '')
        .replace('\\', '\\\\')
        .replace(';', '\\;')
        .replace(',', '\\,')
        .replace('\r\n', '\\n')
        .replace('\n', '\\n')
    )


def compact(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'))


def ensure_schema(conn, pg=False):
    statements = [
        'CREATE TABLE IF NOT EXISTS scheduler_locks(scope TEXT PRIMARY KEY)',
        '''CREATE TABLE IF NOT EXISTS scheduler_weeks (
            scope TEXT NOT NULL, week_start TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
            draft_json TEXT NOT NULL DEFAULT '[]', published_json TEXT NOT NULL DEFAULT '[]',
            published_revision INTEGER NOT NULL DEFAULT 0, published_at TEXT, published_by TEXT,
            PRIMARY KEY(scope,week_start))''',
        '''CREATE TABLE IF NOT EXISTS scheduler_availability (
            scope TEXT NOT NULL, staff_id TEXT NOT NULL, effective_from TEXT NOT NULL,
            revision INTEGER NOT NULL, windows_json TEXT NOT NULL, updated_by TEXT NOT NULL, updated_at TEXT NOT NULL,
            effective_to TEXT,
            PRIMARY KEY(scope,staff_id,effective_from))''',
        """CREATE TABLE IF NOT EXISTS scheduler_availability_days (
            scope TEXT NOT NULL, staff_id TEXT NOT NULL, day TEXT NOT NULL,
            windows_json TEXT NOT NULL, revision INTEGER NOT NULL,
            PRIMARY KEY(scope,staff_id,day))""",
        """CREATE TABLE IF NOT EXISTS scheduler_availability_freezes (
            scope TEXT NOT NULL, month TEXT NOT NULL, PRIMARY KEY(scope,month))""",
        '''CREATE TABLE IF NOT EXISTS scheduler_swaps (
            id TEXT PRIMARY KEY, scope TEXT NOT NULL, week_start TEXT NOT NULL,
            owner_id TEXT NOT NULL, target_id TEXT NOT NULL, source_json TEXT NOT NULL, target_json TEXT,
            status TEXT NOT NULL, revision INTEGER NOT NULL, reason TEXT NOT NULL,
            decision_reason TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)''',
        'CREATE INDEX IF NOT EXISTS scheduler_swaps_scope ON scheduler_swaps(scope,week_start,status)',
        '''CREATE TABLE IF NOT EXISTS scheduler_notifications (
            id TEXT PRIMARY KEY, scope TEXT NOT NULL, staff_id TEXT NOT NULL, event_key TEXT NOT NULL,
            title TEXT NOT NULL, body TEXT NOT NULL, week_start TEXT NOT NULL, schedule_revision INTEGER NOT NULL,
            created_at TEXT NOT NULL, read_at TEXT, acknowledged_at TEXT,
            UNIQUE(scope,staff_id,event_key))''',
        'CREATE INDEX IF NOT EXISTS scheduler_inbox ON scheduler_notifications(scope,staff_id,created_at)',
        'CREATE INDEX IF NOT EXISTS scheduler_notification_event ON scheduler_notifications(scope,event_key)',
        """CREATE TABLE IF NOT EXISTS scheduler_messages (
            scope TEXT NOT NULL, id TEXT NOT NULL, sender_id TEXT NOT NULL,
            sender_name TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
            recipients_json TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(scope,id))""",
        'CREATE INDEX IF NOT EXISTS scheduler_messages_recent ON scheduler_messages(scope,created_at)',
        '''CREATE TABLE IF NOT EXISTS scheduler_audit (
            id TEXT PRIMARY KEY, scope TEXT NOT NULL, action TEXT NOT NULL, actor TEXT NOT NULL,
            details_json TEXT NOT NULL, created_at TEXT NOT NULL)''',
    ]
    for sql in statements:
        conn.execute(sql)
    if pg:
        conn.execute('ALTER TABLE scheduler_availability ADD COLUMN IF NOT EXISTS effective_to TEXT')
    elif not any(row[1] == 'effective_to' for row in conn.execute('PRAGMA table_info(scheduler_availability)')):
        conn.execute('ALTER TABLE scheduler_availability ADD COLUMN effective_to TEXT')
    if pg:
        roles={r['rolname'] for r in conn.execute("SELECT rolname FROM pg_roles WHERE rolname IN ('anon','authenticated')").fetchall()}
        for table in ('scheduler_locks','scheduler_weeks','scheduler_availability','scheduler_availability_days','scheduler_availability_freezes','scheduler_swaps','scheduler_notifications','scheduler_messages','scheduler_audit'):
            conn.execute(f'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY')
            conn.execute(f'REVOKE ALL ON TABLE {table} FROM PUBLIC')
            for role in sorted(roles):
                conn.execute(f'REVOKE ALL ON TABLE {table} FROM {role}')


class Scheduler:
    def __init__(self, conn, scope, staff, actor, staff_id=None, manager=False, pg=False, leave=None, now=None, legacy_loader=None, can_freeze=False, inbox_id=None):
        self.conn,self.scope,self.pg=conn,scope,pg
        self.actor,self.staff_id,self.manager=actor,str(staff_id) if staff_id is not None else None,manager
        self.staff={str(s['id']):s for s in staff if s.get('active',True)}
        self.legacy_loader=legacy_loader
        self.can_freeze=can_freeze
        self.inbox_id=inbox_id or self.staff_id
        self.leave=leave or []
        self.now=(now or datetime.now(timezone.utc)).isoformat()
        self.q('INSERT INTO scheduler_locks VALUES (?) ON CONFLICT(scope) DO NOTHING',(scope,))
        self.q('SELECT scope FROM scheduler_locks WHERE scope=?'+(' FOR UPDATE' if pg else ''),(scope,)).fetchone()

    def q(self, sql, args=()):
        return self.conn.execute(sql.replace('?','%s') if self.pg else sql,args)

    def require_manager(self):
        if not self.manager:
            raise SchedulingDenied('Only a manager can change or publish the team schedule')

    def audit(self, action, details):
        self.q('INSERT INTO scheduler_audit VALUES (?,?,?,?,?,?)',(str(uuid.uuid4()),self.scope,action,self.actor,compact(details),self.now))

    def week(self, value):
        value=monday(value)
        self.q('INSERT INTO scheduler_weeks(scope,week_start) VALUES (?,?) ON CONFLICT(scope,week_start) DO NOTHING',(self.scope,value))
        row=dict(self.q('SELECT * FROM scheduler_weeks WHERE scope=? AND week_start=?',(self.scope,value)).fetchone())
        if not row['revision'] and self.legacy_loader:
            imported=self.legacy_loader(value)
            if imported:
                shifts=self.normalise(value, imported)
                self.q('UPDATE scheduler_weeks SET draft_json=?,revision=1 WHERE scope=? AND week_start=?',(compact(shifts),self.scope,value))
                self.audit('import_legacy_draft',{'week':value,'shifts':len(shifts),'original_rows_preserved':True})
                row['draft_json']=compact(shifts);row['revision']=1
        return row

    def match_revision(self, row, revision):
        if revision is None or int(revision)!=row['revision']:
            raise SchedulingConflict('This schedule changed on another device. Refresh before saving.')

    def normalise(self, week, shifts):
        if not isinstance(shifts,list) or len(shifts)>300:
            raise SchedulingError('Provide at most 300 shifts per week')
        start=date.fromisoformat(monday(week));seen=set();clean=[]
        for shift in shifts:
            staff_id=str(shift.get('staff_id',''))
            if staff_id not in self.staff:
                raise SchedulingError('A shift refers to inactive staff or another branch')
            day=date.fromisoformat(str(shift.get('day','')))
            if not start<=day<start+timedelta(days=7):
                raise SchedulingError('Every shift must belong to the selected week')
            begin,end=minutes(shift.get('start')),minutes(shift.get('end'))
            rest=int(shift.get('break_minutes',0))
            if end<=begin or not 0<=rest<end-begin:
                raise SchedulingError('End must follow start and breaks must be shorter than the shift')
            shift_id=str(shift.get('id') or uuid.uuid4())
            if len(shift_id)>100 or shift_id in seen:
                raise SchedulingError('Shift IDs must be unique within the week')
            seen.add(shift_id)
            clean.append({'id':shift_id,'staff_id':staff_id,'day':day.isoformat(),
                          'start':f'{begin//60:02}:{begin%60:02}','end':f'{end//60:02}:{end%60:02}',
                          'break_minutes':rest,'kind':str(shift.get('kind') or 'Teaching')[:60],
                          'location':str(shift.get('location') or '')[:120],'notes':str(shift.get('notes') or '')[:1000]})
        return sorted(clean,key=lambda s:(s['day'],s['start'],s['staff_id'],s['id']))

    def availability_rows(self):
        return [dict(r) for r in self.q('SELECT * FROM scheduler_availability WHERE scope=? ORDER BY effective_from',(self.scope,)).fetchall()]

    def daily_availability(self, first, last):
        rows = self.q(
            'SELECT staff_id,day,windows_json,revision FROM scheduler_availability_days WHERE scope=? AND day BETWEEN ? AND ?',
            (self.scope, first, last),
        ).fetchall()
        return [{**dict(row), 'windows': json.loads(row['windows_json'])} for row in rows]

    def frozen_months(self):
        return {row['month'] for row in self.q(
            'SELECT month FROM scheduler_availability_freezes WHERE scope=?', (self.scope,)
        ).fetchall()}

    def availability_month(self, month_value):
        month_key, first, last, _ = month_bounds_and_weeks(month_value)
        return {
            'ok': True, 'month': month_key, 'can_freeze': self.can_freeze,
            'frozen': month_key in self.frozen_months(),
            'days': [{k: row[k] for k in ('staff_id', 'day', 'windows', 'revision')}
                     for row in self.daily_availability(first.isoformat(), last.isoformat())
                     if row['staff_id'] in self.staff],
        }

    def freeze_availability(self, payload):
        if not self.can_freeze:
            raise SchedulingDenied('Only an administrator can freeze or reopen availability.')
        frozen = payload.get('frozen')
        if not isinstance(frozen, bool) or not payload.get('month'):
            raise SchedulingError('Choose a month and whether to freeze it.')
        month_key, _, _, _ = month_bounds_and_weeks(payload['month'])
        if frozen:
            self.q('INSERT INTO scheduler_availability_freezes VALUES (?,?) ON CONFLICT DO NOTHING',
                   (self.scope, month_key))
        else:
            self.q('DELETE FROM scheduler_availability_freezes WHERE scope=? AND month=?', (self.scope, month_key))
        self.audit('availability_freeze', {'month': month_key, 'frozen': frozen})
        return {'ok': True, 'month': month_key, 'frozen': frozen}

    def availability_staff_id(self, payload):
        sid = str(payload.get('staff_id') or self.staff_id or '')
        if sid not in self.staff or (not self.manager and sid != self.staff_id):
            raise SchedulingDenied('You can only update your own availability')
        return sid

    def save_availability_days(self, payload):
        sid = self.availability_staff_id(payload)
        month_key, first, last, _ = month_bounds_and_weeks(payload.get('month'))
        if month_key in self.frozen_months():
            raise SchedulingConflict('Availability is frozen for this month.')
        entries = payload.get('days')
        if not isinstance(entries, list) or not 1 <= len(entries) <= last.day:
            raise SchedulingError('Select one or more dates in this month.')
        revisions = {row['day']: row['revision'] for row in self.daily_availability(first.isoformat(), last.isoformat())
                     if row['staff_id'] == sid}
        changes = {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise SchedulingError('Provide an availability entry for each date.')
            day = date.fromisoformat(str(entry.get('day')))
            key = day.isoformat()
            if not first <= day <= last or key in changes:
                raise SchedulingError('Each date must be unique and within the selected month.')
            revision = revisions.get(key, 0)
            if entry.get('revision') != revision:
                raise SchedulingConflict('Availability changed on another device. Refresh before saving.')
            state = entry.get('state')
            if state not in ('available', 'unavailable', 'recurring'):
                raise SchedulingError('Choose Available, Unavailable, or Use recurring hours.')
            windows = None if state == 'recurring' else []
            if state == 'available':
                start, end = entry.get('start'), entry.get('end')
                if minutes(end) <= minutes(start):
                    raise SchedulingError('The end time must be after the start time.')
                windows = [{'start': start, 'end': end}]
            changes[key] = (windows, revision + 1)

        for day, (windows, revision) in changes.items():
            self.q("""INSERT INTO scheduler_availability_days (scope,staff_id,day,windows_json,revision)
                 VALUES (?,?,?,?,?) ON CONFLICT(scope,staff_id,day)
                 DO UPDATE SET windows_json=excluded.windows_json,revision=excluded.revision""",
                 (self.scope, sid, day, compact(windows), revision))
        self.audit('availability_days', {'staff_id': sid, 'month': month_key, 'days': changes})
        if not self.manager:
            first_change = date.fromisoformat(min(changes))
            self.notify_managers(f'availability-days:{uuid.uuid4()}', 'Staff availability changed',
                                 f'{self.staff[sid]["name"]} updated calendar availability for {month_key}.',
                                 (first_change - timedelta(days=first_change.weekday())).isoformat())
        return {'ok': True, 'days_saved': len(changes)}

    def checks(self, shifts):
        errors=[];warnings=[];availability=self.availability_rows()
        dates = [shift['day'] for shift in shifts]
        daily = {(row['staff_id'], row['day']): row['windows']
                 for row in self.daily_availability(min(dates), max(dates))
                 if row['windows'] is not None} if dates else {}
        for shift in shifts:
            sid=shift['staff_id'];name=self.staff.get(sid,{}).get('name','Inactive staff')
            if sid not in self.staff:
                errors.append(f'{name}: inactive or unavailable staff member')
                continue
            begin,end=minutes(shift['start']),minutes(shift['end'])
            for other in shifts:
                if shift['id']<other['id'] and sid==other['staff_id'] and shift['day']==other['day'] and begin<minutes(other['end']) and end>minutes(other['start']):
                    errors.append(f'{name}: overlapping shifts on {shift["day"]}')
            records=[a for a in availability if a['staff_id']==sid and a['effective_from']<=shift['day']
                     and (a['effective_to'] is None or a['effective_to']>=shift['day'])]
            windows=json.loads(records[-1]['windows_json']) if records else {}
            key=str(date.fromisoformat(shift['day']).weekday())
            effective_windows = daily.get((sid, shift['day']), windows.get(key))
            if effective_windows is None:
                warnings.append(f'{name}: availability not provided for {shift["day"]}')
            elif not any(minutes(w['start'])<=begin and end<=minutes(w['end']) for w in effective_windows):
                errors.append(f'{name}: outside available hours on {shift["day"]}')
            for item in self.leave:
                if str(item['staff_id'])==sid and item['start_date']<=shift['day']<=item['end_date']:
                    errors.append(f'{name}: approved time off on {shift["day"]}')
        return {'conflicts':sorted(set(errors)),'warnings':sorted(set(warnings))}

    def save(self, payload):
        self.require_manager();row=self.week(payload.get('week_start'));self.match_revision(row,payload.get('revision'))
        shifts=self.normalise(row['week_start'],payload.get('shifts'))
        self.q('UPDATE scheduler_weeks SET draft_json=?,revision=revision+1 WHERE scope=? AND week_start=?',(compact(shifts),self.scope,row['week_start']))
        self.audit('save_draft',{'week':row['week_start'],'revision':row['revision']+1,'before':json.loads(row['draft_json']),'after':shifts})
        return {'ok':True,'revision':row['revision']+1,**self.checks(shifts)}

    def copy(self, payload, preview=False):
        self.require_manager();source=self.week(payload.get('source_week'));target=self.week(payload.get('week_start'))
        if source['week_start']==target['week_start']:
            raise SchedulingError('Source and target weeks must differ')
        if payload.get('mode') not in ('merge','replace') or payload.get('source_version') not in ('published','draft'):
            raise SchedulingError('Choose merge/replace and published/draft source')
        self.match_revision(target,payload.get('revision'))
        version='published_revision' if payload['source_version']=='published' else 'revision'
        if not preview and int(payload.get('source_revision',-1))!=source[version]:
            raise SchedulingConflict('The source week changed after preview. Preview again.')
        items=json.loads(source['published_json'] if payload['source_version']=='published' else source['draft_json'])
        if not items:
            raise SchedulingError('The selected source schedule has no shifts')
        offset=date.fromisoformat(target['week_start'])-date.fromisoformat(source['week_start'])
        copied=[{**s,'id':str(uuid.uuid4()),'day':(date.fromisoformat(s['day'])+offset).isoformat()} for s in items]
        existing=json.loads(target['draft_json']) if payload['mode']=='merge' else []
        key=lambda s:tuple(s.get(k) for k in ('staff_id','day','start','end','kind','location','break_minutes'))
        keys={key(s) for s in existing}
        shifts=existing+[s for s in copied if key(s) not in keys]
        shifts=self.normalise(target['week_start'],shifts)
        if not preview:
            result=self.save({'week_start':target['week_start'],'revision':target['revision'],'shifts':shifts})
            self.audit('copy_week',{'source_week':source['week_start'],'target_week':target['week_start'],'mode':payload['mode'],'source_version':payload['source_version']})
            return result
        return {'ok':True,'source_revision':source[version],'revision':target['revision'],'shifts':shifts,**self.checks(shifts)}

    def publish(self, payload, title='Schedule published'):
        self.require_manager();row=self.week(payload.get('week_start'));self.match_revision(row,payload.get('revision'))
        shifts=json.loads(row['draft_json']);checks=self.checks(shifts)
        if not row['revision']:
            raise SchedulingError('Save a draft before publishing')
        if checks['conflicts']:
            raise SchedulingError('Resolve conflicts before publishing: '+'; '.join(checks['conflicts']))
        if checks['warnings'] and not payload.get('accept_warnings'):
            raise SchedulingError('Review and explicitly accept missing-availability warnings before publishing')
        if row['published_revision'] and row['draft_json']==row['published_json']:
            return {'ok':True,'notifications_created':0,'message':'No changes since the last publication'}
        self.q('UPDATE scheduler_weeks SET published_json=draft_json,published_revision=revision,published_at=?,published_by=? WHERE scope=? AND week_start=?',(self.now,self.actor,self.scope,row['week_start']))
        recipients={s['staff_id'] for s in shifts+json.loads(row['published_json'])}
        count=0
        for sid in sorted(recipients & self.staff.keys()):
            self.notify(sid,f'published:{row["week_start"]}:{row["revision"]}',title,
                        f'Week of {row["week_start"]}, revision {row["revision"]}. Review your shifts and acknowledge this revision.',row['week_start'],row['revision'])
            count+=1
        self.audit('publish',{'week':row['week_start'],'revision':row['revision'],'recipients':sorted(recipients),'warnings_accepted':bool(payload.get('accept_warnings'))})
        return {'ok':True,'notifications_created':count,'message':'Published; in-app notifications are available. Email/SMS were not sent.'}

    def notify(self, sid, key, title, body, week, revision=0):
        self.q('''INSERT INTO scheduler_notifications
            (id,scope,staff_id,event_key,title,body,week_start,schedule_revision,created_at)
            VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(scope,staff_id,event_key) DO NOTHING''',
            (str(uuid.uuid4()),self.scope,sid,key,title,body,week,revision,self.now))

    def notify_managers(self, key, title, body, week):
        roles={'owner','admin','administrator','principal_owner','principal','office_manager','office manager','manager'}
        for sid, person in self.staff.items():
            if str(person.get('role','')).lower() in roles:
                self.notify(sid,key,title,body,week)

    def availability(self, payload):
        sid = self.availability_staff_id(payload)
        frozen_months = self.frozen_months()
        entries = payload.get('profiles', [payload])
        if not isinstance(entries, list) or not 1 <= len(entries) <= 52:
            raise SchedulingError('Provide between 1 and 52 availability profiles.')
        profiles = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise SchedulingError('Provide an availability profile for each date range.')
            effective = date.fromisoformat(str(entry.get('effective_from'))).isoformat()
            end_value = entry.get('effective_to')
            effective_to = date.fromisoformat(str(end_value)).isoformat() if end_value else None
            if effective_to and effective_to < effective:
                raise SchedulingError('Effective to must be on or after Effective from.')
            windows = entry.get('windows')
            if not isinstance(windows, dict) or set(windows) - set(map(str, range(7))):
                raise SchedulingError('Availability must use weekdays 0–6')
            for values in windows.values():
                if values is None:
                    continue
                if not isinstance(values, list) or len(values) > 1:
                    raise SchedulingError('Provide at most one availability window per day')
                for window in values:
                    if not isinstance(window, dict) or minutes(window.get('end')) <= minutes(window.get('start')):
                        raise SchedulingError('Availability windows must have an end time after their start.')
            old = self.q(
                'SELECT revision,effective_to FROM scheduler_availability WHERE scope=? AND staff_id=? AND effective_from=?',
                (self.scope, sid, effective),
            ).fetchone()
            revision = old['revision'] if old else 0
            if int(entry.get('revision', -1)) != revision:
                raise SchedulingConflict('Availability changed on another device. Refresh before saving.')
            affected_end = max(effective_to or '9999-12-31', (old['effective_to'] or '9999-12-31') if old else effective)
            if any(effective[:7] <= month_key <= affected_end[:7] for month_key in frozen_months):
                raise SchedulingConflict('This availability range overlaps a frozen month.')
            profiles.append((effective, effective_to, windows, revision + 1))

        profiles.sort(key=lambda profile: profile[0])
        for previous, following in zip(profiles, profiles[1:]):
            if previous[1] is None or previous[1] >= following[0]:
                raise SchedulingError('Availability profiles in one save must have separate date ranges.')

        for effective, effective_to, windows, revision in profiles:
            self.q("""INSERT INTO scheduler_availability
                (scope,staff_id,effective_from,revision,windows_json,updated_by,updated_at,effective_to)
                VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(scope,staff_id,effective_from) DO UPDATE SET revision=excluded.revision,
                windows_json=excluded.windows_json,updated_by=excluded.updated_by,
                updated_at=excluded.updated_at,effective_to=excluded.effective_to""",
                (self.scope, sid, effective, revision, compact(windows), self.actor, self.now, effective_to))
            self.audit('availability', {'staff_id': sid, 'effective_from': effective,
                                        'effective_to': effective_to, 'windows': windows, 'revision': revision})
        if not self.manager:
            effective, _, _, revision = profiles[0]
            day = date.fromisoformat(effective)
            self.notify_managers(
                f'availability:{sid}:{effective}:{revision}', 'Staff availability changed',
                f'{self.staff[sid]["name"]} updated availability effective {effective}. Review unpublished schedules.',
                (day - timedelta(days=day.weekday())).isoformat(),
            )
        return {'ok': True, 'profiles_saved': len(profiles)}

    def request_swap(self, payload):
        if not self.staff_id or self.staff_id not in self.staff:
            raise SchedulingDenied('Sign in as the staff member offering the shift')
        row=self.week(payload.get('week_start'));published=json.loads(row['published_json'])
        source=next((s for s in published if s['id']==payload.get('source_id') and s['staff_id']==self.staff_id),None)
        target_id=str(payload.get('target_staff_id',''))
        if not source or target_id not in self.staff or target_id==self.staff_id:
            raise SchedulingError('Choose your published shift and another active colleague')
        target=next((s for s in published if s['id']==payload.get('target_shift_id') and s['staff_id']==target_id),None)
        if payload.get('target_shift_id') and not target:
            raise SchedulingError('The colleague exchange shift is no longer available')
        reason=str(payload.get('reason','')).strip()
        if not reason:
            raise SchedulingError('A swap reason is required')
        for request in self.swap_rows():
            if request['status'] in ('awaiting_colleague','awaiting_manager') and (json.loads(request['source_json'])['id']==source['id'] or request['target_json'] and json.loads(request['target_json'])['id']==source['id']):
                raise SchedulingConflict('This shift already has a pending request')
        request_id=str(uuid.uuid4())
        self.q('INSERT INTO scheduler_swaps VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (request_id,self.scope,row['week_start'],self.staff_id,target_id,compact(source),compact(target) if target else None,'awaiting_colleague',1,reason[:1000],'',self.now,self.now))
        self.notify(target_id,'swap-offer:'+request_id,'Shift cover / exchange requested',f'{self.staff[self.staff_id]["name"]} requests a shift change. Review the Swaps tab.',row['week_start'])
        self.audit('request_swap',{'id':request_id,'owner_id':self.staff_id,'target_id':target_id})
        return {'ok':True,'id':request_id}

    def swap_rows(self):
        return [dict(r) for r in self.q('SELECT * FROM scheduler_swaps WHERE scope=? ORDER BY created_at DESC',(self.scope,)).fetchall()]

    def decide_swap(self, payload):
        request=next((r for r in self.swap_rows() if r['id']==payload.get('id')),None)
        if not request:
            raise SchedulingError('Swap request not found in this branch')
        if int(payload.get('revision',-1))!=request['revision']:
            raise SchedulingConflict('This swap changed. Refresh before deciding.')
        action=payload.get('action');status=request['status'];reason=str(payload.get('reason','')).strip()
        if action=='cancel' and self.staff_id==request['owner_id'] and status in ('awaiting_colleague','awaiting_manager'):
            state='cancelled'
        elif action in ('accept','decline') and self.staff_id==request['target_id'] and status=='awaiting_colleague':
            state='awaiting_manager' if action=='accept' else 'rejected'
        elif action in ('approve','reject') and self.manager and status in ('awaiting_colleague','awaiting_manager'):
            if not reason:
                raise SchedulingError('Manager decisions require a reason')
            if action=='approve' and status!='awaiting_manager':
                raise SchedulingError('The colleague must accept before manager approval')
            state='approved' if action=='approve' else 'rejected'
        else:
            raise SchedulingDenied('This decision is not permitted for your role or the current request status')
        if state=='approved':
            row=self.week(request['week_start'])
            if row['draft_json']!=row['published_json']:
                raise SchedulingConflict('This week has unpublished edits. Publish or discard the draft before approving a swap.')
            shifts=json.loads(row['published_json']);source=json.loads(request['source_json']);target=json.loads(request['target_json']) if request['target_json'] else None
            for expected in [source]+([target] if target else []):
                if not any(s==expected for s in shifts):
                    raise SchedulingConflict('A requested shift changed after submission. Cancel this request and submit a new one.')
            for shift in shifts:
                if shift['id']==source['id']:
                    shift['staff_id']=request['target_id']
                elif target and shift['id']==target['id']:
                    shift['staff_id']=request['owner_id']
            checks=self.checks(shifts)
            if checks['conflicts']:
                raise SchedulingError('Swap conflicts: '+'; '.join(checks['conflicts']))
            saved=self.save({'week_start':row['week_start'],'revision':row['revision'],'shifts':shifts})
            self.publish({'week_start':row['week_start'],'revision':saved['revision'],'accept_warnings':True},'Schedule updated after approved swap')
        self.q('UPDATE scheduler_swaps SET status=?,revision=revision+1,decision_reason=?,updated_at=? WHERE scope=? AND id=?',(state,reason[:1000],self.now,self.scope,request['id']))
        if state=='awaiting_manager':
            self.notify_managers('swap-approval:'+request['id'], 'Shift change needs approval',
                                 'The colleague accepted a shift change. Review conflicts in Shift swaps before approving.', request['week_start'])
        for sid in (request['owner_id'],request['target_id']):
            self.notify(sid,f'swap:{request["id"]}:{request["revision"]+1}','Shift request updated',f'Request status: {state.replace("_"," ")}. '+reason[:500],request['week_start'])
        self.audit('swap_'+state,{'id':request['id'],'reason':reason})
        return {'ok':True,'status':state}

    def message_receipts(self, page=0):
        if not self.manager:
            raise SchedulingDenied('Only school managers can view message confirmations.')
        limit = 25
        offset = page * limit
        messages = self.q(
            """SELECT id,sender_name,title,recipients_json,created_at FROM scheduler_messages
               WHERE scope=? ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?""", (self.scope, limit + 1, offset)
        ).fetchall()
        rows = self.q(
            """SELECT n.event_key,n.staff_id,n.read_at
               FROM (SELECT id FROM scheduler_messages WHERE scope=? ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?) m
               JOIN scheduler_notifications n ON n.scope=? AND n.event_key='message:' || m.id""",
            (self.scope, limit, offset, self.scope),
        ).fetchall()
        reads = {(row['event_key'], row['staff_id']): row['read_at'] for row in rows}
        return [
            {'id': row['id'], 'title': row['title'], 'sender_name': row['sender_name'], 'created_at': row['created_at'],
             'recipients': [{'name': name, 'read_at': reads.get(('message:' + row['id'], sid))}
                            for sid, name in json.loads(row['recipients_json']).items()]}
            for row in messages[:limit]
        ], len(messages) > limit

    def send_message(self, payload, directory, sender_name):
        if not self.inbox_id:
            raise SchedulingDenied('An active school operations account is required.')
        try:
            message_id = str(uuid.UUID(str(payload.get('request_id'))))
        except ValueError:
            raise SchedulingError('A valid message request ID is required.')
        title, body = payload.get('title'), payload.get('body')
        if not isinstance(title, str) or not isinstance(body, str):
            raise SchedulingError('Enter a subject and message.')
        title, body = title.strip(), body.strip()
        if not 1 <= len(title) <= 120 or not 1 <= len(body) <= 4000:
            raise SchedulingError('Enter a subject up to 120 characters and a message up to 4,000 characters.')

        selection = payload.get('recipients')
        if selection == 'all':
            ids = list(directory)
        elif isinstance(selection, list) and all(isinstance(sid, str) for sid in selection):
            ids = list(dict.fromkeys(selection))
        else:
            raise SchedulingError('Choose All or select at least one colleague.')

        existing = self.q(
            'SELECT sender_id,title,body,recipients_json FROM scheduler_messages WHERE scope=? AND id=?',
            (self.scope, message_id),
        ).fetchone()
        if existing:
            previous = json.loads(existing['recipients_json'])
            if (existing['sender_id'] != self.inbox_id or existing['title'] != title or existing['body'] != body
                    or (selection != 'all' and set(previous) != set(ids))):
                raise SchedulingConflict('This message request was already used.')
            return {'ok': True, 'sent': len(previous)}

        if not ids or any(sid not in directory or sid == self.inbox_id for sid in ids):
            raise SchedulingError('Choose active colleagues from this branch.')
        recipients = {sid: directory[sid] for sid in ids}
        self.q("""INSERT INTO scheduler_messages
            (scope,id,sender_id,sender_name,title,body,recipients_json,created_at) VALUES (?,?,?,?,?,?,?,?)""",
            (self.scope, message_id, self.inbox_id, sender_name, title, body, compact(recipients), self.now))
        day = date.fromisoformat(self.now[:10])
        week = (day - timedelta(days=day.weekday())).isoformat()
        for sid in recipients:
            self.notify(sid, 'message:' + message_id, title, body, week)
        return {'ok': True, 'sent': len(recipients)}

    def inbox_action(self, payload):
        row=self.q('SELECT * FROM scheduler_notifications WHERE scope=? AND id=? AND staff_id=?',(self.scope,str(payload.get('id','')),self.inbox_id or '')).fetchone()
        if not row:
            raise SchedulingDenied('Only the recipient can read or acknowledge this notification')
        if payload.get('action') not in ('read','acknowledge'):
            raise SchedulingError('Choose read or acknowledge')
        if payload['action']=='acknowledge' and row['schedule_revision']:
            current=self.week(row['week_start'])
            if row['schedule_revision']!=current['published_revision']:
                raise SchedulingConflict('A newer schedule is published. Review and acknowledge the latest revision.')
        self.q('UPDATE scheduler_notifications SET read_at=COALESCE(read_at,?),acknowledged_at=CASE WHEN ? THEN COALESCE(acknowledged_at,?) ELSE acknowledged_at END WHERE scope=? AND id=?',
               (self.now,payload['action']=='acknowledge',self.now,self.scope,row['id']))
        return {'ok':True}

    def snapshot(self, week):
        row=self.week(week)
        published=json.loads(row['published_json']);draft=json.loads(row['draft_json'])
        shifts = draft if self.manager else self.shared_shifts(published)
        team = [{k:s[k] for k in ('id','staff_id','day','start','end','kind')} for s in published]
        inbox = [dict(r) for r in self.q(
            """SELECT n.*, m.sender_name FROM scheduler_notifications n
               LEFT JOIN scheduler_messages m ON m.scope=n.scope AND n.event_key='message:' || m.id
               WHERE n.scope=? AND n.staff_id=?
               ORDER BY CASE WHEN n.read_at IS NULL THEN 0 ELSE 1 END,n.created_at DESC,n.id DESC LIMIT 100""",
            (self.scope, self.inbox_id or ''),
        ).fetchall()]
        swaps=[r for r in self.swap_rows() if self.manager or self.staff_id in (r['owner_id'],r['target_id'])]
        availability = [
            {k: r[k] for k in ('staff_id', 'effective_from', 'effective_to', 'revision', 'windows_json')}
            for r in self.availability_rows() if r['staff_id'] in self.staff
        ]
        receipts=[dict(r) for r in self.q('SELECT staff_id,created_at,read_at,acknowledged_at FROM scheduler_notifications WHERE scope=? AND week_start=? AND schedule_revision=?',(self.scope,row['week_start'],row['published_revision'])).fetchall()] if self.manager and row['published_revision'] else []
        return {'ok':True,'actor':{'name':self.actor,'staff_id':self.staff_id,'manager':self.manager},
                'week_start':row['week_start'],'revision':row['revision'] if self.manager else None,
                'published_revision':row['published_revision'],'published_at':row['published_at'],
                'has_unpublished_changes':row['draft_json']!=row['published_json'] if self.manager else False,
                'shifts':shifts,'team_shifts':team,'staff':[{'id':sid,'name':s['name'],'role':s.get('role','staff')} for sid,s in self.staff.items()],
                'availability':availability,'swaps':swaps,'inbox':inbox,'receipts':receipts,
                'checks':self.checks(draft) if self.manager else {'conflicts':[],'warnings':[]},
                'audit':[dict(r) for r in self.q('SELECT * FROM scheduler_audit WHERE scope=? ORDER BY created_at DESC LIMIT 75',(self.scope,)).fetchall()] if self.manager else []}

    def shared_shifts(self, published):
        return [
            {**shift, 'notes': ''} if shift['staff_id'] != self.staff_id else shift
            for shift in published
        ]

    def month_snapshot(self, month_str=None):
        month_key, first_day, last_day, mondays = month_bounds_and_weeks(month_str)
        first_iso, last_iso = first_day.isoformat(), last_day.isoformat()
        weeks_out = []
        visible_shifts = []
        published_shifts = []
        all_conflicts = []
        all_warnings = []
        receipts = []

        for ws in mondays:
            row = self.week(ws)
            pub = json.loads(row['published_json'])
            draft = json.loads(row['draft_json'])
            in_month_pub = [s for s in pub if first_iso <= s['day'] <= last_iso]
            in_month_draft = [s for s in draft if first_iso <= s['day'] <= last_iso]

            if self.manager:
                chk = self.checks(draft)
                all_conflicts.extend(chk['conflicts'])
                all_warnings.extend(chk['warnings'])
                visible_shifts.extend(in_month_draft)
                published_shifts.extend(in_month_pub)
                if row['published_revision']:
                    week_receipts = [
                        dict(r)
                        for r in self.q(
                            'SELECT staff_id,created_at,read_at,acknowledged_at FROM scheduler_notifications WHERE scope=? AND week_start=? AND schedule_revision=?',
                            (self.scope, ws, row['published_revision']),
                        ).fetchall()
                    ]
                    receipts.extend([{'week_start': ws, **r} for r in week_receipts])
                weeks_out.append({
                    'week_start': ws,
                    'revision': row['revision'],
                    'published_revision': row['published_revision'],
                    'published_at': row['published_at'],
                    'has_unpublished_changes': row['draft_json'] != row['published_json'],
                    'shift_count': len(in_month_draft),
                    'published_shift_count': len(in_month_pub),
                    'checks': chk,
                })
            else:
                shared = self.shared_shifts(in_month_pub)
                visible_shifts.extend(shared)
                published_shifts.extend(shared)
                weeks_out.append({
                    'week_start': ws,
                    'revision': None,
                    'published_revision': row['published_revision'],
                    'published_at': row['published_at'],
                    'has_unpublished_changes': False,
                    'shift_count': len(shared),
                    'published_shift_count': len(shared),
                })

        visible_shifts.sort(key=lambda s: (s['day'], s['start'], s['staff_id'], s['id']))
        published_shifts.sort(key=lambda s: (s['day'], s['start'], s['staff_id'], s['id']))

        return {
            'ok': True,
            'actor': {'name': self.actor, 'staff_id': self.staff_id, 'manager': self.manager},
            'month': month_key,
            'month_label': first_day.strftime('%B %Y'),
            'first_day': first_iso,
            'last_day': last_iso,
            'weeks': weeks_out,
            'shifts': visible_shifts,
            'published_shifts': published_shifts,
            'staff': [{'id': sid, 'name': s['name'], 'role': s.get('role', 'staff')} for sid, s in self.staff.items()],
            'checks': {'conflicts': sorted(set(all_conflicts)), 'warnings': sorted(set(all_warnings))} if self.manager else {'conflicts': [], 'warnings': []},
            'receipts': receipts,
        }

    def publish_month(self, payload):
        self.require_manager()
        month_key, _, _, mondays = month_bounds_and_weeks(payload.get('month'))
        accept_warnings = bool(payload.get('accept_warnings'))
        candidates = []
        any_drafts = False
        all_conflicts = []
        all_warnings = []

        for ws in mondays:
            row = self.week(ws)
            draft = json.loads(row['draft_json'])
            if row['revision'] and draft:
                any_drafts = True
            if row['revision'] and (row['draft_json'] != row['published_json'] or not row['published_revision']):
                chk = self.checks(draft)
                all_conflicts.extend(chk['conflicts'])
                all_warnings.extend(chk['warnings'])
                candidates.append((ws, row, draft))

        if not any_drafts:
            raise SchedulingError('Save at least one draft shift in this month before publishing')
        if not candidates:
            return {'ok': True, 'month': month_key, 'weeks_published': 0, 'notifications_created': 0, 'message': 'All weeks in this month are already published with no changes.'}
        if all_conflicts:
            raise SchedulingError('Resolve conflicts before publishing month: ' + '; '.join(sorted(set(all_conflicts))))
        if all_warnings and not accept_warnings:
            raise SchedulingError('Review and explicitly accept missing-availability warnings before publishing month')

        total_notifs = 0
        for ws, row, _ in candidates:
            res = self.publish({'week_start': ws, 'revision': row['revision'], 'accept_warnings': True}, title=f'{month_key} schedule published')
            total_notifs += int(res.get('notifications_created') or 0)

        self.audit('publish_month', {'month': month_key, 'weeks_published': len(candidates), 'warnings_accepted': accept_warnings})
        return {
            'ok': True,
            'month': month_key,
            'weeks_published': len(candidates),
            'notifications_created': total_notifs,
            'message': f'Published {len(candidates)} week(s) for {month_key}; in-app notifications are available.',
        }

    def copy_month(self, payload, preview=False):
        self.require_manager()
        src_month, src_first, src_last, src_mondays = month_bounds_and_weeks(payload.get('source_month'))
        tgt_month, tgt_first, tgt_last, tgt_mondays = month_bounds_and_weeks(payload.get('target_month'))
        if src_month == tgt_month:
            raise SchedulingError('Source and target months must differ')
        mode = payload.get('mode')
        src_ver = payload.get('source_version')
        if mode not in ('merge', 'replace') or src_ver not in ('published', 'draft'):
            raise SchedulingError('Choose merge/replace and published/draft source')

        src_first_iso, src_last_iso = src_first.isoformat(), src_last.isoformat()
        tgt_first_iso, tgt_last_iso = tgt_first.isoformat(), tgt_last.isoformat()
        offset = date.fromisoformat(tgt_mondays[0]) - date.fromisoformat(src_mondays[0])

        src_shifts = []
        for ws in src_mondays:
            row = self.week(ws)
            items = json.loads(row['published_json'] if src_ver == 'published' else row['draft_json'])
            src_shifts.extend([s for s in items if src_first_iso <= s['day'] <= src_last_iso])
        if not src_shifts:
            raise SchedulingError(f'No shifts found in {src_month} ({src_ver})')

        mapped_by_week = {ws: [] for ws in tgt_mondays}
        for s in src_shifts:
            new_day = date.fromisoformat(s['day']) + offset
            new_iso = new_day.isoformat()
            if not (tgt_first_iso <= new_iso <= tgt_last_iso):
                continue
            target_ws = (new_day - timedelta(days=new_day.weekday())).isoformat()
            if target_ws in mapped_by_week:
                mapped_by_week[target_ws].append({**s, 'id': str(uuid.uuid4()), 'day': new_iso})

        all_resulting = []
        all_conflicts = []
        all_warnings = []
        weeks_updated = 0
        key_fn = lambda s: tuple(s.get(k) for k in ('staff_id', 'day', 'start', 'end', 'kind', 'location', 'break_minutes'))

        for ws in tgt_mondays:
            row = self.week(ws)
            existing = json.loads(row['draft_json'])
            if mode == 'replace':
                # Preserve shifts outside tgt_month on shared boundary weeks
                kept = [s for s in existing if not (tgt_first_iso <= s['day'] <= tgt_last_iso)]
            else:
                kept = list(existing)
            keys = {key_fn(s) for s in kept}
            added = [s for s in mapped_by_week.get(ws, []) if key_fn(s) not in keys]
            combined = self.normalise(ws, kept + added)
            chk = self.checks(combined)
            all_conflicts.extend(chk['conflicts'])
            all_warnings.extend(chk['warnings'])
            all_resulting.extend([s for s in combined if tgt_first_iso <= s['day'] <= tgt_last_iso])
            if not preview and (mode == 'replace' or added):
                self.save({'week_start': ws, 'revision': row['revision'], 'shifts': combined})
                weeks_updated += 1

        if not preview:
            self.audit('copy_month', {'source_month': src_month, 'target_month': tgt_month, 'mode': mode, 'source_version': src_ver, 'weeks_updated': weeks_updated})
        return {
            'ok': True,
            'source_month': src_month,
            'target_month': tgt_month,
            'weeks_updated': weeks_updated,
            'shifts': sorted(all_resulting, key=lambda s: (s['day'], s['start'], s['staff_id'])),
            'conflicts': sorted(set(all_conflicts)),
            'warnings': sorted(set(all_warnings)),
        }

    def export_ics(self, *, month_str=None, week_start=None, scope_mode='mine', tz_name='America/Edmonton', centre_name='SMP After School'):
        if week_start:
            ws = monday(week_start)
            start_d = date.fromisoformat(ws)
            end_d = start_d + timedelta(days=6)
            mondays = [ws]
            label = f'Week of {ws}'
        else:
            month_key, start_d, end_d, mondays = month_bounds_and_weeks(month_str)
            label = start_d.strftime('%B %Y')

        start_iso, end_iso = start_d.isoformat(), end_d.isoformat()
        include_team = self.manager and scope_mode == 'team'
        if not include_team and not self.staff_id:
            raise SchedulingDenied('A linked staff profile is required to export personal shifts')

        events = []
        for ws in mondays:
            row = self.week(ws)
            if not row['published_revision']:
                continue
            for s in json.loads(row['published_json']):
                if not (start_iso <= s['day'] <= end_iso):
                    continue
                if not include_team and s['staff_id'] != self.staff_id:
                    continue
                events.append(s)

        events.sort(key=lambda s: (s['day'], s['start'], s['staff_id'], s['id']))
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        lines = [
            'BEGIN:VCALENDAR',
            'VERSION:2.0',
            'PRODID:-//SMP After School//Schedule Builder//EN',
            'CALSCALE:GREGORIAN',
            'METHOD:PUBLISH',
            f'X-WR-CALNAME:{_ics_escape(centre_name)} — {_ics_escape(label)}',
            f'X-WR-TIMEZONE:{_ics_escape(tz_name)}',
        ]
        for s in events:
            day_compact = s['day'].replace('-', '')
            st_compact = s['start'].replace(':', '') + '00'
            en_compact = s['end'].replace(':', '') + '00'
            staff_name = self.staff.get(s['staff_id'], {}).get('name', 'Staff')
            summary = f"{staff_name}: {s['kind']}" if include_team else f"{s['kind']} Shift"
            if s.get('location'):
                summary += f" ({s['location']})"
            desc_parts = [f"Centre: {centre_name}", f"Role/Type: {s['kind']}"]
            if int(s.get('break_minutes') or 0) > 0:
                desc_parts.append(f"Unpaid break: {s['break_minutes']} min")
            if s.get('notes'):
                desc_parts.append(f"Notes: {s['notes']}")
            lines.extend([
                'BEGIN:VEVENT',
                f'UID:{s["id"]}@smp-afterschools.org',
                f'DTSTAMP:{stamp}',
                f'DTSTART;TZID={_ics_escape(tz_name)}:{day_compact}T{st_compact}',
                f'DTEND;TZID={_ics_escape(tz_name)}:{day_compact}T{en_compact}',
                f'SUMMARY:{_ics_escape(summary)}',
                *([f'LOCATION:{_ics_escape(s["location"])}'] if s.get('location') else []),
                f'DESCRIPTION:{_ics_escape(" | ".join(desc_parts))}',
                'END:VEVENT',
            ])
        lines.append('END:VCALENDAR')
        return '\r\n'.join(lines) + '\r\n'
