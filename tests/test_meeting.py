import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'shared/runtime'))
import meeting as m


class MeetingFixture(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name);self.project=self.base/'project with spaces';self.project.mkdir()
        self.config={'project_dir':str(self.project),'settings_file':str(self.project/'settings.md'),
                     'runtime_dir':str(self.base/'runtime'),'project_manager_model':'gpt-6-astra',
                     'meeting_zellij_session':'fixture'}
        self.tabs=[];self.calls=[]
        def zellij(session,*args):
            self.calls.append((session,args))
            if args[0]=='query-tab-names':return '\n'.join(self.tabs)
            if args[0]=='new-tab':self.tabs.append(args[args.index('--name')+1]);return '3'
            return ''
        for p in (patch.object(m,'zellij',side_effect=zellij),patch.object(m,'call',return_value='INITIAL_COMMAND'),patch.object(m.shutil,'which',return_value='/bin/fixture')):
            p.start();self.addCleanup(p.stop)
    def record(self,harness='codex',kind='planning'):
        return m.read(m.namespace(self.config,harness)/(kind+'.json'))
    def notes(self):
        p=self.base/'notes.md';p.write_text('Agreed scope; unresolved question.');return str(p)


class Meetings(MeetingFixture):
    def test_main_pm_prompt_owns_delivery_and_does_not_complete_at_end_of_planning(self):
        m.launch({**self.config,'project_manager_model':'fable'},'claude-code','pm')
        prompt=self.record('claude-code','pm')['prompt']
        self.assertIn('main Project Manager',prompt)
        self.assertIn('native specialist subagents',prompt)
        self.assertIn('checkpoint pm',prompt)
        self.assertNotIn('Do not claim a worker',prompt)
        self.assertNotIn('complete pm',prompt)
    def test_main_pm_rejects_changed_model_and_open_legacy_meeting(self):
        m.launch(self.config,'codex','planning')
        with self.assertRaisesRegex(ValueError,'older direct PM meeting'):
            m.launch(self.config,'codex','pm')
        self.tabs.clear()
        m.launch(self.config,'codex','pm')
        with self.assertRaisesRegex(ValueError,'different model or effort'):
            m.launch({**self.config,'project_manager_effort':'low'},'codex','pm')
    def test_launch_and_duplicate_focus(self):
        first=m.launch(self.config,'codex','planning')
        second=m.launch(self.config,'codex','planning')
        self.assertEqual(second['action'],'focused');self.assertEqual(first['tab'],second['tab'])
        self.assertEqual(sum(a[0]=='new-tab' for _,a in self.calls),1)
    def test_project_and_harness_isolation(self):
        other={**self.config,'project_dir':str(self.base/'different')}
        self.assertNotEqual(m.namespace(other,'codex'),m.namespace(self.config,'codex'))
        self.assertNotEqual(m.namespace(self.config,'codex'),m.namespace(self.config,'claude-code'))
    def test_dry_run_no_state_or_zellij(self):
        m.launch(self.config,'codex','retro',True)
        self.assertEqual(self.calls,[]);self.assertFalse((self.base/'runtime').exists())
    def test_explicit_models_efforts_and_safe_argv(self):
        for harness,model in [('codex','gpt-6-astra'),('claude-code','fable')]:
            m.launch({**self.config,'project_manager_model':model,'project_manager_effort':'high'},harness,'planning')
            record=self.record(harness);argv=m.harness_argv(record)
            self.assertIn(model,argv);self.assertNotIn('--print',argv);self.assertNotIn('exec',argv)
            self.assertEqual(record['project'],str(self.project))
            self.assertIn('high',' '.join(argv));self.assertIn('skills/plan/SKILL.md',argv[-1])
    def test_invalid_effort_no_launch(self):
        with self.assertRaises(ValueError):m.launch({**self.config,'project_manager_effort':'typo'},'codex','planning')
        self.assertEqual(self.calls,[])
    def test_missing_session_fails(self):
        with patch.dict(os.environ,{},clear=True),self.assertRaises(ValueError):
            m.launch({k:v for k,v in self.config.items() if k!='meeting_zellij_session'},'codex','planning')
    def test_ambiguous_launch_not_repeated(self):
        with patch.object(m,'zellij',side_effect=ValueError('response lost')):
            with self.assertRaises(ValueError):m.launch(self.config,'codex','planning')
        with self.assertRaisesRegex(ValueError,'unresolved'):m.launch(self.config,'codex','planning')
    def test_checkpoint_exact_resume(self):
        m.launch(self.config,'codex','planning')
        sid='12345678-1234-4234-8234-123456789abc'
        m.update(self.config,'codex','planning','checkpoint',self.notes(),sid)
        self.tabs.clear();m.update(self.config,'codex','planning','reconcile',reason='Closed tab; confirmed no process')
        m.launch(self.config,'codex','planning')
        argv=m.harness_argv(self.record());self.assertEqual(argv[1:3],['resume',sid])
        self.assertTrue(Path(self.record()['checkpoint']).exists())
    def test_complete_event_idempotent_and_preserves_pause(self):
        m.launch(self.config,'codex','retro')
        with m.transaction(self.config) as state:state['paused']=True
        for _ in range(2):m.update(self.config,'codex','retro','complete',self.notes())
        state=m.read(m.root(self.config)/'state.json')
        self.assertTrue(state['paused']);self.assertEqual(len(state['events']),1)
        self.assertEqual(state['events'][0]['kind'],'external')
        old=self.record(kind='retro');m.launch(self.config,'codex','retro')
        self.assertNotEqual(old['tab'],self.record(kind='retro')['tab'])
    def test_old_meeting_cannot_complete_replacement(self):
        m.launch(self.config,'codex','planning')
        with patch.dict(os.environ,{'SQUAD_MEETING_ID':'stale'}),self.assertRaises(ValueError):
            m.update(self.config,'codex','planning','complete',self.notes())
    def test_runner_pins_environment_and_keeps_interruption(self):
        m.launch(self.config,'codex','planning');r=self.record()
        with patch.dict(os.environ,{'SQUAD_SETTINGS':'wrong','CLAUDECODE':'1','CODEX_THREAD_ID':'parent'}),patch.object(m.subprocess,'call',return_value=1) as call:
            self.assertEqual(m.run_meeting(r['record_path']),1)
        env=call.call_args.kwargs['env'];self.assertEqual(env['SQUAD_SETTINGS'],self.config['settings_file'])
        self.assertNotIn('CODEX_THREAD_ID',env);self.assertNotIn('CLAUDECODE',env)
        self.assertEqual(self.record()['status'],'interrupted')
    def test_hook_binds_native_session_id(self):
        m.launch(self.config,'codex','planning');r=self.record()
        sid='12345678-1234-4234-8234-123456789abc'
        with patch.dict(os.environ,{'SQUAD_MEETING_ID':r['id'],'SQUAD_MEETING_RECORD':r['record_path']}),patch.object(sys,'stdin',io.StringIO(json.dumps({'session_id':sid}))),patch('builtins.print'):
            m.session_hook()
        self.assertEqual(self.record()['session_id'],sid)
    def test_interrupted_existing_tab_reopens_instead_of_focusing_dead_pane(self):
        m.launch(self.config,'codex','planning');r=self.record()
        r['status']='interrupted';m.atomic(r['record_path'],r)
        again=m.launch(self.config,'codex','planning')
        self.assertEqual(again['action'],'launched');self.assertNotEqual(again['tab'],r['tab'])
    def test_reconcile_rejects_live_tab(self):
        m.launch(self.config,'codex','planning')
        with self.assertRaises(ValueError):m.update(self.config,'codex','planning','reconcile',reason='test')


PLUGIN=Path(__file__).resolve().parents[1]/'plugins/claude-code/squad'
RULE=PLUGIN/'docs/board-chat.md'


class BoardChatLaunch(MeetingFixture):
    """Board chat reaches only the main Claude Code PM, and only when it is on."""
    def setUp(self):
        super().setUp()
        self.config.update(project_manager_model='fable',scratch_root=str(self.base/'scratch'))
        # The shared copy has no plugin docs beside it; the plugin copies do.
        p=patch.object(m,'board_rule',return_value=RULE);p.start();self.addCleanup(p.stop)
    def argv(self,kind='pm',harness='claude-code',**config):
        m.launch({**self.config,**config},harness,kind)
        return m.harness_argv(self.record(harness,kind))
    def env(self,kind='pm',harness='claude-code',**config):
        m.launch({**self.config,**config},harness,kind);r=self.record(harness,kind)
        with patch.object(m.subprocess,'call',return_value=0) as call:
            m.run_meeting(r['record_path'])
        return call.call_args.kwargs['env']
    def test_the_pm_gets_the_rule_as_its_system_prompt_when_on(self):
        argv=self.argv(board_chat='on')
        flag=argv.index('--append-system-prompt-file')
        self.assertEqual(argv[flag+1],str(RULE));self.assertTrue(RULE.is_file())
        self.assertEqual(argv[-1],self.record('claude-code','pm')['prompt'])
    def test_the_rule_is_passed_again_on_resume(self):
        m.launch({**self.config,'board_chat':'on'},'claude-code','pm');r=self.record('claude-code','pm')
        r.update(status='interrupted',session_id='12345678-1234-4234-8234-123456789abc');m.atomic(r['record_path'],r)
        self.tabs.clear()
        argv=self.argv(board_chat='on')
        self.assertIn('--resume',argv);self.assertIn('--append-system-prompt-file',argv)
    def test_off_missing_other_kinds_and_codex_get_no_rule(self):
        self.assertNotIn('--append-system-prompt-file',self.argv(board_chat='off'))
        for kind in ('planning','retro'):
            self.tabs.clear()
            self.assertNotIn('--append-system-prompt-file',self.argv(kind,board_chat='on'))
        self.tabs.clear()
        self.assertNotIn('--append-system-prompt-file',self.argv('pm','codex',board_chat='on',project_manager_model='gpt-6-astra'))
    def test_no_key_means_off(self):
        self.assertNotIn('--append-system-prompt-file',self.argv())
    def test_the_pm_environment_names_the_board_state_only_when_on(self):
        env=self.env(board_chat='on')
        self.assertEqual(env['SQUAD_BOARD_STATE'],str(self.base/'scratch/board-chat'))
        self.assertEqual((self.base/'scratch/board-chat').stat().st_mode&0o777,0o700)
    def test_an_inherited_board_state_never_reaches_a_session_that_is_off(self):
        with patch.dict(os.environ,{'SQUAD_BOARD_STATE':str(self.base/'other')}):
            env=self.env(board_chat='off')
        self.assertNotIn('SQUAD_BOARD_STATE',env)
        self.tabs.clear()
        with patch.dict(os.environ,{'SQUAD_BOARD_STATE':str(self.base/'other')}):
            env=self.env('planning',board_chat='on')
        self.assertNotIn('SQUAD_BOARD_STATE',env)
    def test_a_missing_rule_file_refuses_the_launch(self):
        with patch.object(m,'board_rule',return_value=self.base/'absent.md'):
            with self.assertRaisesRegex(ValueError,'board chat'):
                m.launch({**self.config,'board_chat':'on'},'claude-code','pm')
        self.assertFalse(any(a[0]=='new-tab' for _,a in self.calls))


class BoardChatPackagedLaunchers(unittest.TestCase):
    """The packaged launchers, including the conductor's start.sh path, carry the rule."""
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        base=Path(self.temp.name);self.project=base/'project';(self.project/'.claude').mkdir(parents=True)
        self.settings=self.project/'.claude/squad.local.md'
        self.settings.write_text(f'---\nrepository: fixture/example\nscratch_root: {base}/scratch\n'
                                 'project_manager_model: fable\nmeeting_zellij_session: fixture\nboard_chat: on\n---\n')
        self.env={k:v for k,v in os.environ.items() if not k.startswith(('SQUAD_','CLAUDE','ZELLIJ'))}
        self.env.update(HOME=str(base),SQUAD_SETTINGS=str(self.settings))
    def dry_run(self,script,*args):
        out=__import__('subprocess').run(['bash',str(PLUGIN/'scripts'/script),*args],cwd=self.project,
                                         env=self.env,text=True,capture_output=True)
        self.assertEqual(out.returncode,0,out.stderr)
        plan=json.loads(out.stdout)
        # start.sh goes through the launcher (one role, its argv); meeting.sh keeps its command.
        return plan['roles'][0]['argv'] if 'roles' in plan else plan['command']
    def test_squad_start_and_the_conductor_relaunch_pass_the_packaged_rule(self):
        # conductor.sh relaunches with `start.sh delivery`; squad start runs start.sh too.
        self.assertIn('start.sh" delivery',(PLUGIN/'scripts/conductor.sh').read_text())
        for script,args in (('start.sh',('delivery','--dry-run')),('meeting.sh',('start','pm','--dry-run'))):
            command=self.dry_run(script,*args)
            flag=command.index('--append-system-prompt-file')
            self.assertEqual(Path(command[flag+1]),RULE.resolve(),script)
    def test_off_in_the_settings_file_passes_nothing(self):
        self.settings.write_text(self.settings.read_text().replace('board_chat: on','board_chat: off'))
        self.assertNotIn('--append-system-prompt-file',self.dry_run('start.sh','delivery','--dry-run'))

if __name__=='__main__':unittest.main()
