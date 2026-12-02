"""Native concurrent waves through official simulation and standalone CULS."""
from dataclasses import replace
import json
from pathlib import Path
import pytest
from culsma.driver.models import ProgramExecutionRequest
from culsma_opentrons.config import DeckConfiguration
from culsma_opentrons.models import SimulatorBinding, WellAddress, DriverValidationError
from culsma_opentrons.operations import ResolvedContainerRef
from culsma_opentrons.modules.models import OrbitalShakeIntent, TemperatureHoldIntent
from culsma_opentrons.plugin import SimulatorSessionFactory
from culsma_opentrons.standalone import StandaloneProgramExecutor


def workstation(plates=3, modules=2, heat=False):
    slots=['D1','D2','C2','B2','B3','A2']
    return {'robot_type':'Flex','api_level':'2.20','pipette':'flex_1channel_1000','mount':'left',
        'tiprack':{'load_name':'opentrons_flex_96_tiprack_1000ul','slot':'D3'},
        'labware':{f'p{i}':{'load_name':'nest_96_wellplate_200ul_flat','slot':slots[i]} for i in range(plates)},
        'bindings':{f'entry.s{i}::alloc':{'labware':f'p{i}','well':'A1'} for i in range(plates)},
        'modules':{f'm{i}':({'model':'temperature module gen2','slot':slot} if heat else
                    {'model':'heaterShakerModuleV1','slot':slot,'adapter':'opentrons_96_flat_bottom_adapter'})
                   for i,slot in enumerate((['C1','B1','A1'] if heat else ['C1','C3','B1'])[:modules])}}


def source(plates=3, heat=False):
    declarations='\n'.join(f'let a{i}=well(capacity=200uL,load=[content(kind=chemical,type=solvent,code="WATER"):100uL]);' for i in range(plates))
    group='let samples=group(['+','.join(f'a{i}' for i in range(plates))+']);'
    action=('with env(thermal=37C,duration=15s) { hold(sample=samples); }' if heat else
            'agit(sample=samples,mode=shake,motion=orbital,rate=500rpm,duration=15s);')
    return declarations+'\n'+group+'\n'+action+'\n'


def request(directory, plates=3, heat=False, modules=2):
    program=directory/'input.culs';program.write_text(source(plates,heat))
    config=directory/'deck.json';config.write_text(json.dumps(workstation(plates,modules,heat)))
    return ProgramExecutionRequest((program,), 'opentrons-simulator', config, directory/'run')


@pytest.mark.parametrize('heat',[False,True])
@pytest.mark.parametrize('plates,modules',[(1,1),(3,2),(4,2),(6,3)])
def test_standalone_culs_capacity_and_simultaneous_hold(tmp_path,heat,plates,modules):
    result=StandaloneProgramExecutor().execute(request(tmp_path,plates,heat,modules))
    assert result['summary']['runtime_ok'], result['run']['diagnostics']
    receipt=next(r for r in result['run']['state']['artifacts']['device_execution']['receipts'] if r['operation_kind']=='processing')
    rounds=receipt['round_receipts']
    waves=[r for r in rounds if r['payload']['operation_kind']=='processing_wave']
    assert len(waves)==(plates+modules-1)//modules
    assert sum(r['payload']['hold_seconds'] for r in waves)==15*len(waves)
    assert sum(len(r['payload']['module_ids']) for r in waves)==plates
    assert all(r['outcome']=='completed' for r in rounds)
    assert all(sum('Delaying' in c for c in r['payload']['commands'])==1 for r in waves)
    assert len([r for r in rounds if r['payload']['operation_kind']=='labware_move'])==2*plates


def open_pool(tmp_path, plates=3, modules=2):
    raw=workstation(plates,modules)
    session=SimulatorSessionFactory().create(DeckConfiguration.from_dict(raw),tmp_path)
    bindings=tuple(SimulatorBinding(ResolvedContainerRef(k),WellAddress(**v)) for k,v in raw['bindings'].items())
    intent=OrbitalShakeIntent('shake',tuple(b.reference for b in bindings),500,15)
    return session,intent,bindings


def test_planner_public_contracts(tmp_path):
    session,intent,bindings=open_pool(tmp_path)
    try:
        pool=session.processing_pool
        assert pool.assign({'a':['x','y'],'b':['x']})=={'b':'x','a':'y'}
        plan=pool.plan(intent,bindings)
        assert [[p.module_id for p in w] for w in plan]==[['m0','m1'],['m0']]
        assert all(p.home.startswith(('D','C')) for w in plan for p in w)
        assert not session.backend.protocol.commands()
        with pytest.raises(DriverValidationError,match='Include all'):
            pool.plan(replace(intent,targets=intent.targets[:1]),(*bindings,SimulatorBinding(ResolvedContainerRef('extra'),WellAddress('p0','A2'))))
        with pytest.raises(DriverValidationError):
            pool.plan(replace(intent,rate_rpm=4000),bindings)
    finally: session.close()


@pytest.mark.parametrize('fault',['start','hold','stop'])
def test_fault_stops_every_started_module_and_prevents_next_wave(tmp_path,monkeypatch,fault):
    session,intent,bindings=open_pool(tmp_path)
    try:
        plan=session.processing_pool.plan(intent,bindings)
        stops=[]
        for name,module in session.backend.modules.items():
            original=module.deactivate_shaker
            def stop(original=original,name=name):
                stops.append(name)
                if fault=='stop' and name=='m0': raise RuntimeError('lost stop')
                return original()
            monkeypatch.setattr(module,'deactivate_shaker',stop)
        def fail(*a,**k): raise RuntimeError('lost command')
        if fault=='start': monkeypatch.setattr(session.backend.modules['m1'],'set_and_wait_for_shake_speed',fail)
        if fault=='hold': monkeypatch.setattr(session.backend.protocol,'delay',fail)
        ok,receipts=session.processing_pool.execute(intent,bindings,plan)
        assert not ok and stops==['m0','m1']
        assert session.backend.poisoned
        assert {k:v for k,v in session.motion.positions().items() if not k.startswith('@')}=={'p0':'module:m0','p1':'module:m1','p2':'C2'}
        assert receipts[-1]['outcome']=='unknown'
    finally: session.close()


def test_heated_wave_all_temperatures_ready_before_any_shaking(tmp_path,monkeypatch):
    session,intent,bindings=open_pool(tmp_path,2,2)
    try:
        intent=replace(intent,temperature_celsius=37)
        plan=session.processing_pool.plan(intent,bindings)
        calls=[]
        for name,module in session.backend.modules.items():
            for method in ('set_target_temperature','wait_for_temperature','set_and_wait_for_shake_speed','deactivate_shaker'):
                original=getattr(module,method)
                def invoke(*args, original=original, name=name, method=method, **kwargs):
                    calls.append((name,method))
                    return original(*args,**kwargs)
                monkeypatch.setattr(module,method,invoke)
        ok,receipts=session.processing_pool.execute(intent,bindings,plan)
        assert ok
        assert calls[:6]==[(n,m) for m in ('set_target_temperature','wait_for_temperature','set_and_wait_for_shake_speed') for n in ('m0','m1')]
        assert all(not a.active for a in (session.backend.module_access,session.backend.temperature_access))
    finally: session.close()


def test_wave_preparation_identity_and_explicit_duration(tmp_path):
    session,intent,bindings=open_pool(tmp_path,2,2)
    try:
        loads=session.processing_pool.plan(intent,bindings)[0]
        for load in loads: session.processing_pool.move('load-'+load.labware,load.labware,'module:'+load.module_id)
        native=session.processing_wave
        members=tuple(l.intent for l in loads)
        with pytest.raises(DriverValidationError,match='equal conditions'):
            native.prepare('invalid',(members[0],replace(members[1],duration_seconds=16)),bindings)
        with pytest.raises(DriverValidationError,match='own module'):
            native.prepare('duplicate',(members[0],replace(members[0],step_id='other')),bindings)
        prepared=native.prepare('valid',members,bindings)
        assert native.describe(prepared)['hold_seconds']==15
        with pytest.raises(DriverValidationError): native.execute(replace(prepared,step_id='forged'))
        assert native.execute(prepared).outcome=='completed'
        with pytest.raises(DriverValidationError): native.execute(prepared)
    finally: session.close()


def test_real_cli_plugin_in_process_without_os(tmp_path):
    import os, subprocess, sys
    root=Path(__file__).resolve().parents[1]
    req=request(tmp_path,3)
    output=tmp_path/'result.json'
    command=[sys.executable,'-c',
        '''import importlib.abc
import runpy
import sys

class RejectOSDependency(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "culsma_os" or fullname.startswith("culsma_os."):
            raise AssertionError("Standalone CLI imported Culsma OS")

sys.meta_path.insert(0, RejectOSDependency())
runpy.run_module("culsma", run_name="__main__")
''',
        'run',str(req.input_paths[0]),'--driver','opentrons-simulator','--driver-config',str(req.config_path),
        '--artifacts-dir',str(req.artifacts_dir),'--output',str(output)]
    env={**os.environ,'PYTHONPATH':str(root/'src')}
    result=subprocess.run(command,cwd=root,env=env,capture_output=True,text=True,timeout=60)
    assert result.returncode==0,result.stdout+result.stderr
    data=json.loads(output.read_text())
    assert data['ok']
    evidence=json.loads((req.artifacts_dir/'opentrons/evidence.json').read_text())
    receipt=next(r for r in evidence['receipts'] if r['operation_kind']=='processing')
    waves=[r for r in receipt['round_receipts'] if r['payload']['operation_kind']=='processing_wave']
    assert [len(r['payload']['module_ids']) for r in waves]==[2,1]


def test_wave_helpers_validate_models_and_keep_stopping_after_failure(tmp_path,monkeypatch):
    session,intent,bindings=open_pool(tmp_path,2,2)
    try:
        native=session.processing_wave
        assert native.key(intent)!=native.key(replace(intent,rate_rpm=600))
        native.validate_parameters(intent,'heaterShakerModuleV1')
        for model in ('temperature module gen2','thermocyclerModuleV2'):
            with pytest.raises(DriverValidationError): native.validate_parameters(intent,model)
        with pytest.raises(DriverValidationError):
            native.validate_parameters(TemperatureHoldIntent('t',intent.targets,100,1),'heaterShakerModuleV1')
        loads=session.processing_pool.plan(intent,bindings)[0]
        for load in loads: session.processing_pool.move('load-'+load.labware,load.labware,'module:'+load.module_id)
        members=tuple(session.prepare_orbital_shake(l.intent,bindings) for l in loads)
        wave=native.from_members('wave',members,bindings)
        assert wave.members==members
        assert native.access(members[0])[0] is session.backend.module_access
        module=session.backend.modules['m0']; events=[]
        def fail(): raise RuntimeError('stop lost')
        monkeypatch.setattr(module,'deactivate_shaker',fail)
        assert native.stop(members[0],events)==['stop lost']
        assert [e['status'] for e in events]==['unknown','returned']
    finally: session.close()
