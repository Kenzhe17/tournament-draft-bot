"""Offline, read-only planner for the existing /admin server_audit v1 export.
No Discord client, database, credentials, or mutation execution.
"""
from __future__ import annotations
import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

MAX_AGE = 900


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(',', ':')).encode()).hexdigest()


def sid(value):
    if type(value) is int and 0 < value < 2**63:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal() and 0 < int(value) < 2**63:
        return int(value)
    raise ValueError('invalid Discord ID')


def inspect(snapshot, guild_id, *, now=None):
    if snapshot.get('schema_version') != 1 or snapshot.get('mode') != 'read_only':
        raise ValueError('expected server_audit v1 read_only export')
    if sid(snapshot['guild']['id']) != sid(guild_id):
        raise ValueError('wrong guild')
    stamp = datetime.fromisoformat(snapshot['generated_at_utc'])
    if stamp.tzinfo is None:
        raise ValueError('timezone required')
    age = ((now or datetime.now(timezone.utc)) - stamp).total_seconds()
    if not 0 <= age <= MAX_AGE:
        raise ValueError('snapshot stale or future-dated')
    channels, roles = snapshot['channels'], snapshot['roles']
    if not isinstance(channels, list) or not isinstance(roles, list) or not roles:
        raise ValueError('invalid channels/roles')
    if snapshot['summary']['channels'] != len(channels) or snapshot['summary']['roles'] != len(roles):
        raise ValueError('snapshot counts disagree')
    by_id = {}
    for c in channels:
        cid = sid(c['id'])
        if cid in by_id or not isinstance(c['name'], str) or not isinstance(c['type'], str):
            raise ValueError('duplicate or invalid channel')
        if not isinstance(c['permission_overwrites'], list) or type(c['position']) is not int:
            raise ValueError('missing ACL or position')
        for entry in c['permission_overwrites']:
            sid(entry['target_id'])
            if entry['target_type'] not in ('role','member') or not isinstance(entry['permissions'],dict) or any(type(v) is not bool for v in entry['permissions'].values()):
                raise ValueError('invalid ACL')
        by_id[cid] = c
    rids = [sid(r['id']) for r in roles]
    if len(set(rids)) != len(rids):
        raise ValueError('duplicate role')
    for c in channels:
        if c['category_id'] is not None:
            parent = by_id.get(sid(c['category_id']))
            if not parent or parent['type'] != 'category' or c['type'] == 'category':
                raise ValueError('invalid parent')
    dependencies = {}
    for group, known in [('configured_channel_bindings',set(by_id)),('configured_role_bindings',set(rids))]:
        for key, value in snapshot[group].items():
            for row in value if isinstance(value,list) else [value]:
                for field, check, ids in [('id','found',known),('channel_id','channel_found',set(by_id)),('role_id','role_found',set(rids))]:
                    if row.get(field) is None: continue
                    i = sid(row[field])
                    if row.get(check) is not True or i not in ids:
                        raise ValueError(f'unresolved config reference: {key}')
                    if group == 'configured_channel_bindings' and field != 'role_id':
                        dependencies.setdefault(i,[]).append(key)
    return by_id, dependencies


def structure_hash(snapshot):
    # Ignore changing member counts and timestamp. Preserve all exported
    # channel/role metadata, including names, explicit ACLs and hierarchy.
    return digest({k:snapshot[k] for k in ('channels','roles','configured_channel_bindings','configured_role_bindings')})


def plan(snapshot, manifest, *, now=None):
    gid = sid(manifest['guild_id'])
    channels, deps = inspect(snapshot, gid, now=now)
    if manifest['snapshot_hash'] != structure_hash(snapshot):
        raise ValueError('snapshot drift')
    if manifest.get('schema') != 'riz3-reconstruction/v1' or not isinstance(manifest['actions'],list):
        raise ValueError('invalid manifest')
    seen=set(); steps=[]; blocked=[]
    for action in manifest['actions']:
        cid=sid(action['channel_id'])
        if cid in seen or cid not in channels:
            raise ValueError('duplicate or unknown target')
        seen.add(cid); c=channels[cid]
        if action.get('old_name') != c['name']:
            raise ValueError('old name drift')
        kind=action['action']
        if kind == 'KEEP': continue
        if kind != 'RENAME':
            blocked.append({'channel_id':str(cid),'reason':'unsupported mutation: '+str(kind)})
            continue
        name=action.get('new_name')
        if not isinstance(name,str) or not 1 <= len(name) <= 100 or name != name.strip() or any(ord(x)<32 or ord(x)==127 for x in name) or name == c['name']:
            raise ValueError('invalid new name')
        if c['type'] not in ('text','category','voice','news','forum','stage_voice'):
            blocked.append({'channel_id':str(cid),'reason':'unsupported channel type'}); continue
        # Explicit dependency review is required, never inferred from the
        # config export (runtime PG, name lookups, panels and system IDs absent).
        if action.get('dependency_review') != 'verified' or not isinstance(action.get('review_note'),str) or not action['review_note'].strip():
            blocked.append({'channel_id':str(cid),'reason':'dependency review missing'}); continue
        if action.get('protected') is not False:
            blocked.append({'channel_id':str(cid),'reason':'protected or unclassified'}); continue
        if any(sid(other['id']) != cid and other['category_id']==c['category_id'] and other['name'].casefold()==name.casefold() for other in channels.values()):
            blocked.append({'channel_id':str(cid),'reason':'existing name collision'}); continue
        steps.append({'channel_id':str(cid),'old_name':c['name'],'new_name':name,'before_hash':digest(c),'config_references':sorted(deps.get(cid,[]))})
    keys=[(channels[int(s['channel_id'])]['category_id'],s['new_name'].casefold()) for s in steps]
    if len(set(keys))!=len(keys): raise ValueError('planned name collision')
    return {'schema':'riz3-reconstruction-plan/v1','guild_id':str(gid),'snapshot_hash':structure_hash(snapshot),'mode':'dry_run_only','steps':steps,'blocked':blocked,'review_complete':not blocked,'execution_authorized':False}


def rollback_plan(original_snapshot, current_snapshot, manifest, *, now=None):
    # Revalidate original plan against its original timestamp, then require a
    # fresh current export. Accept only exact expected post-rename records.
    original_time=datetime.fromisoformat(original_snapshot['generated_at_utc'])
    expected=plan(original_snapshot,manifest,now=original_time)
    current,_=inspect(current_snapshot,expected['guild_id'],now=now)
    old={sid(c['id']):c for c in original_snapshot['channels']}
    if set(current)!=set(old): raise ValueError('channel set drift')
    for k in ('roles','configured_channel_bindings','configured_role_bindings'):
        if digest(current_snapshot[k])!=digest(original_snapshot[k]): raise ValueError('role or config drift')
    by_step={int(s['channel_id']):s for s in expected['steps']}
    inverse=[]
    for cid,c in old.items():
        if digest(current[cid])==digest(c): continue
        s=by_step.get(cid)
        if not s or digest(current[cid])!=digest({**c,'name':s['new_name']}):
            raise ValueError('unexpected post-change drift')
    for s in reversed(expected['steps']):
        cid=int(s['channel_id'])
        if current[cid]['name']==s['new_name']:
            inverse.append({'channel_id':s['channel_id'],'old_name':s['new_name'],'new_name':s['old_name'],'before_hash':digest(current[cid])})
    return {'schema':'riz3-reconstruction-rollback/v1','guild_id':expected['guild_id'],'mode':'dry_run_only','steps':inverse,'execution_authorized':False}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('snapshot',type=Path); p.add_argument('manifest',type=Path,nargs='?'); p.add_argument('--current',type=Path)
    a=p.parse_args(); snapshot=json.loads(a.snapshot.read_text())
    if a.manifest is None:
        inspect(snapshot,snapshot['guild']['id']); result={'snapshot_hash':structure_hash(snapshot),'guild_id':str(snapshot['guild']['id'])}
    else:
        manifest=json.loads(a.manifest.read_text())
        result=rollback_plan(snapshot,json.loads(a.current.read_text()),manifest) if a.current else plan(snapshot,manifest)
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__': main()
