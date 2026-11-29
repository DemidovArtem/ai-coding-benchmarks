"""M11-only host dispatch: frozen runner, explicit recovered parent, byte-exact private evidence."""
from pathlib import Path
from unittest.mock import patch
import hashlib, json, os, sqlite3, subprocess, sys
from datetime import datetime, timezone
from experiment import scikit_run as run
from experiment.runner import ROOT, save, trial_lock, setup_fingerprint
from experiment.checkpoint_restore import active_model_processes
from experiment.security import credential_values, redact
sys.path.insert(0,str(ROOT/'vendor/SWE-Milestone'))
config=run.load(ROOT/'reports/scikit_v2_experiment.json')
selection=run.load(ROOT/'reports/scikit_v2_checkpoint_selection.json')
original_load=run.load; original_publish=run.publish
mapping=selection['selected_checkpoints']
assert mapping=={'scikit_v2_serena_r01_s01':'scikit_v2_serena_r01_s01_recovery01'}
def digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def selected_load(path,*args,**kwargs):
 path=Path(path)
 if path.parent==ROOT/'reports' and path.stem in mapping:path=path.with_name(mapping[path.stem]+'.json')
 return original_load(path,*args,**kwargs)
def verify_checkpoint(record):
 assert record['trial_state']=='finished' and not record['collection_errors']
 assert record['cohort']==config['experiment_id'] and record['setup_fingerprint']==setup_fingerprint(config)[0]
 directory=Path(record['artifacts_path']); checkpoint=original_load(directory/'checkpoint.json')
 assert digest(directory/'repository.bundle')==checkpoint['step_bundle_sha256']
 assert digest(directory/'evaluation/source_snapshot.tar')==record['snapshot_sha256']
 stores=original_load(directory/'native_session_store/manifest.json')
 assert set(stores)=={'state_5.sqlite','thread_history_1.sqlite'}
 for name,sha in stores.items():
  path=directory/'native_session_store'/name;assert digest(path)==sha
  with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as db:assert db.execute('pragma integrity_check').fetchone()[0]=='ok'
 files=list((directory/'log/codex').glob('*.jsonl'));assert files
 for path in files:
  for line in path.read_bytes().splitlines():json.loads(line)
 if record['variant']=='ecc':
  proof=original_load(directory/'ecc_checkpoint.json')
  for name,sha in proof['files_sha256'].items():assert digest(directory/name)==sha, name
  assert proof['root_session_id']==record['continuous']['executor_session_id']
 if record['variant']=='serena':
  for name,item in record['skill_state']['after']['files'].items():assert digest(directory/'serena_memories'/name)==item['sha256']
 return {'trial_id':record['trial_id'],'session_id':record['continuous']['executor_session_id'],
  'source_bundle_sha256':checkpoint['step_bundle_sha256'],'native_rollouts':{p.name:digest(p) for p in files},'closed_sqlite_verified':True}
def preserve_private(root,secrets):
 # Raw native evidence stays byte-exact; only curated public records are redacted.
 needles=[value.encode() for value in secrets if value]
 for path in root.rglob('*'):
  if path.is_file() and path.suffix in ('.json','.jsonl','.txt','.log'):
   data=path.read_bytes();assert not any(value in data for value in needles), 'Credential in private evidence; retain container for review'
original_restore_source = run.restore_source
original_trial_id = run.trial_id
recovery_attempts = {
    'scikit_v2_baseline_r01_s02': 'scikit_v2_baseline_r01_s02_recovery02',
    'scikit_v2_caveman_r01_s02': 'scikit_v2_caveman_r01_s02_recovery01',
}
historical_failures = ('scikit_v2_baseline_r01_s02', 'scikit_v2_baseline_r01_s02_recovery01',
                       'scikit_v2_caveman_r01_s02')
container_suffix = {'baseline': '-failed-s02-recovery01', 'caveman': '-interrupted-s02'}

def recovery_trial_id(variant, repetition, step, config=None):
    name = original_trial_id(variant, repetition, step, config)
    return recovery_attempts.get(name, name)

def restore_source(setup, config, parent):
    git = setup.docker_exec_git

    def checked_git(*args):
        if args == ('init', '-q'):
            # Keep HEAD on a name absent from both bundles during fetch.
            args += ('--initial-branch=experiment-restore',)
        if args[:3] == ('checkout', '-B', 'main'):
            # The disposable image already has untracked source before checkout.
            args = ('checkout', '--force', *args[1:])
        result = git(*args)
        result.check_returncode()
        return result

    with patch.object(setup, 'docker_exec_git', checked_git):
        return original_restore_source(setup, config, parent)

def prove_source_restore(parent):
    image = config['benchmark']['skill_runtime_image_id']
    container = subprocess.check_output(
        ['docker', 'run', '--rm', '-d', '--pull=never', '--network=none',
         '--entrypoint', 'sleep', image, '180'], text=True).strip()

    class OfflineSetup:
        container_name = container

        def docker_exec(self, args, *, user):
            return subprocess.run(['docker', 'exec', '--user', user, '-w', '/testbed', container, *args],
                                  capture_output=True, text=True, check=True)

        def docker_exec_git(self, *args):
            return subprocess.run(['docker', 'exec', '-w', '/testbed', container, 'git',
                                   '-c', 'safe.directory=/testbed', *args], capture_output=True, text=True)

    try:
        setup = OfflineSetup()
        setup.docker_exec(['test', '-f', '/testbed/.binder/postBuild'], user='root')
        expected = parent['ending_commit']
        assert restore_source(setup, config, parent) == expected
        for ref in ('HEAD', 'refs/tags/agent-impl-M06'):
            result = setup.docker_exec_git('rev-parse', '--verify', ref + '^{commit}')
            result.check_returncode()
            assert result.stdout.strip() == expected
        status = setup.docker_exec_git('status', '--porcelain')
        status.check_returncode()
        assert not status.stdout
        return {'parent_trial': parent['trial_id'], 'head_and_m06_tag': expected,
                'clean_worktree': True, 'image_id': image, 'network': 'none'}
    finally:
        subprocess.run(['docker', 'stop', container], check=True, capture_output=True)

def publish(record):
 record['execution_amendment']={'host_adapter_sha256':digest(__file__),
  'checkpoint_selection':'reports/scikit_v2_checkpoint_selection.json',
  'parent_selection':'Use the approved successful Serena M06 recovery; preserve original failed report.',
  'native_preservation':'Private native bytes checked for exact credentials and preserved; curated public records redacted.',
  'frozen_runner_and_conditions_unchanged':True}
 preceding = next((name for name, attempt in recovery_attempts.items() if attempt == record['trial_id']), None)
 if preceding:
  record['recovery_of'] = preceding
  record['execution_amendment']['failure_before_model'] = True
 record['execution_amendment']['source_restore'] = 'Initialize Git on an unused branch, force checkout in the disposable image, and check each Git command. Same source bundles and tags.'
 if record['trial_state']=='finished' and not record['collection_errors']:
  try:record['checkpoint_verification']=verify_checkpoint(record)
  except Exception as error:
   record['collection_errors'].append('Checkpoint verification: '+type(error).__name__)
   record['failure_category']='collection_failure'
 original_publish(json.loads(redact(json.dumps(record),credential_values(Path.home()/'.codex/auth.json'))))
run.load=selected_load;run.redact_artifacts=preserve_private;run.publish=publish
run.restore_source=restore_source;run.trial_id=recovery_trial_id
lock=trial_lock(ROOT/'results/scikit_runtime')
for name in subprocess.check_output(['docker','ps','--format','{{.Names}}'],text=True).splitlines():
 if config['trial_prefix'] in name:assert not active_model_processes(name), 'Observe retained model before dispatch'
run.require_ready(config,'M11')
assert original_load(ROOT/'reports/scikit_v2_m11_image_acquisition.json')['state']=='verified'
assert digest(ROOT/'reports'/ (mapping['scikit_v2_serena_r01_s01']+'.json'))==selection['selected_report_sha256']
parents=[selected_load(ROOT/'reports'/(run.trial_id(v,1,1,config)+'.json')) for v in config['variants']]
proof={'cohort':config['experiment_id'],'milestone':'M11','adapter_sha256':digest(__file__),
 'parent_checkpoints':[verify_checkpoint(r) for r in parents], 'zero_model_calls':True,
 'frozen_setup_fingerprint':setup_fingerprint(config)[0], 'approved_parent_selection':mapping,
 'original_failure_sha256':digest(ROOT/'reports/scikit_v2_serena_r01_s01.json'),
 'scope':'M11 r01 only; stop before later graders; no changes to task, model, native messages, evaluator or quarantine.'}
assert len({r['session_id'] for r in proof['parent_checkpoints']})==5
failed_paths = [ROOT / 'reports' / (name + '.json') for name in historical_failures]
for path in failed_paths:
    failed = original_load(path)
    parent = next(record for record in parents if record['variant'] == failed['variant'])
    assert failed['trial_state'] == 'failed' and failed['usage']['executor']['turns'] == 0
    assert failed['continuous']['executor_session_id'] == parent['continuous']['executor_session_id']
    assert not (Path(failed['artifacts_path']) / 'quota_before_model.json').exists()
proof['pre_model_failure_sha256'] = {path.name: digest(path) for path in failed_paths}
proof['recovery_attempts'] = recovery_attempts
proof_path = ROOT / 'reports/scikit_v2_m11_recovery02_preflight.json'
if '--preflight' in sys.argv:
    proof['restored_sources'] = [prove_source_restore(parent) for parent in parents]
    save(proof_path, proof)
    print('M11_RECOVERY_PREFLIGHT_PASSED', flush=True)
    sys.exit(0)

verified = original_load(proof_path)
assert verified and len(verified['restored_sources']) == len(parents)
assert {key: value for key, value in verified.items() if key != 'restored_sources'} == proof
(ROOT / 'results/scikit_v2_runtime_build/M11-queue.pid').write_text(str(os.getpid()) + '\n')
failures = []
for variant in config['variants']:
    name = run.trial_id(variant, 1, 2, config)
    report_path = ROOT / 'reports' / (name + '.json')
    if report_path.exists():
        verify_checkpoint(original_load(report_path))
        continue
    assert not (ROOT / 'results/trials' / name).exists(), 'Uncollected attempt needs inspection'
    if variant in container_suffix:
        retained = f'm11-scikit_v2_{variant}_r01-runner'
        preserved = retained + container_suffix[variant]
        current = subprocess.run(
            ['docker', 'inspect', '--format', '{{.State.Status}} {{.Image}}', retained],
            capture_output=True, text=True)
        if current.returncode == 0:
            state, image = current.stdout.split()
            assert state in ('running', 'exited') and image == config['benchmark']['skill_runtime_image_id']
            if state == 'running':
                assert not active_model_processes(retained)
                subprocess.run(['docker', 'stop', retained], check=True)
            subprocess.run(['docker', 'rename', retained, preserved], check=True)
        subprocess.run(['docker', 'inspect', preserved, '--format', '{{.Id}}'], check=True)
    print('Dispatch', variant, 'r01 M11', flush=True)
    try:
        run.run_one(config, variant, 1, 2)
    except Exception:
        if not report_path.exists():
            raise
        failures.append(name)
        print('Attempt retained:', name, flush=True)
    else:
        print('Collected', name, flush=True)
    assert {path.name: digest(path) for path in failed_paths} == proof['pre_model_failure_sha256']
    assert digest(ROOT / 'reports/scikit_v2_serena_r01_s01.json') == proof['original_failure_sha256']
if failures:
    raise RuntimeError('Resolve current-task attempts before advancing: ' + ', '.join(failures))
print('M11 row complete; stop before M12.1 acquisition.', flush=True)
