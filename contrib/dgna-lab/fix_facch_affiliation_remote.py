"""Fix DGNA ACK affiliation in the isolated FACCH source, preserving v1 evidence."""
import difflib
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

ROOT=Path('/home/claude/tetra-callsign-lab/20261128-01a220e2')
SOURCE=ROOT/'source-dgna-facch'
BASE=Path('/tmp/tpi-local-source')
archive=ROOT/'facch-v1'
archive.mkdir(exist_ok=False)
for name in ['bluestation-bs-dgna-facch','build-facch.log','build-facch-result.json',
             'facch-source-manifest.json','dgna-facch.patch']:
    shutil.copy2(ROOT/name,archive/name)
journal=subprocess.check_output(['journalctl','-u','bluestation-bs.service',
                                '--since','2026-11-28 21:59:10','--no-pager','-o','short-iso-precise'],text=True)
(archive/'rejected-calls.log').write_text(journal)


def replace(path,before,after):
    s=path.read_text()
    if s.count(before)!=1:raise RuntimeError(f'Expected one anchor: {path}: {before[:60]}')
    path.write_text(s.replace(before,after))


ss=SOURCE/'crates/tetra-entities/src/cmce/subentities/ss_bs.rs'
replace(ss,'pub fn route_re_deliver(&mut self, _queue: &mut MessageQueue, mut message: SapMsg) {',
        'pub fn route_re_deliver(&mut self, _queue: &mut MessageQueue, mut message: SapMsg) -> Vec<(u32,LabAck)> {')
replace(ss,'let SapMsgInner::LcmcMleUnitdataInd(prim)=&mut message.msg else { return; };',
        'let SapMsgInner::LcmcMleUnitdataInd(prim)=&mut message.msg else { return Vec::new(); };')
replace(ss,'''            Ok(acks)=>for ack in acks { tracing::info!("DGNA LAB ACK issi={} kind={} gssi={} result={} attached={:?} complete={:?}",
                issi,ack.kind,ack.gssi,ack.result,ack.attached,ack.complete); },
            Err(error)=>tracing::warn!("DGNA LAB U-FACILITY issi={} ignored: {}",issi,error),''',
'''            Ok(acks)=>{
                for ack in &acks { tracing::info!("DGNA LAB ACK issi={} kind={} gssi={} result={} attached={:?} complete={:?}",
                    issi,ack.kind,ack.gssi,ack.result,ack.attached,ack.complete); }
                acks.into_iter().map(|ack|(issi,ack)).collect()
            },
            Err(error)=>{tracing::warn!("DGNA LAB U-FACILITY issi={} ignored: {}",issi,error);Vec::new()},''')
cmce=SOURCE/'crates/tetra-entities/src/cmce/cmce_bs.rs'
replace(cmce,'                self.ss.route_re_deliver(_queue, message);',
'''                for (issi,ack) in self.ss.route_re_deliver(_queue, message) {
                    self.cc.handle_dgna_lab_ack(_queue,issi,&ack);
                }''')

cc=SOURCE/'crates/tetra-entities/src/cmce/subentities/cc_bs.rs'
method=r'''
    /// DGNA attachment is implicit in the successful ASSIGN ACK, not a separate MM attach.
    pub fn handle_dgna_lab_ack(&mut self, queue: &mut MessageQueue, issi: u32,
                              ack: &super::ss_bs::LabAck) -> bool {
        if self.config.config().brew.is_some() || ![2501206,2503492].contains(&issi)
            || ack.gssi != 909001 || ack.result != 1
            || !self.config.state_read().subscribers.is_registered(issi) { return false; }
        let action=match (ack.kind,ack.attached,ack.complete) {
            (8,Some(true),_) => BrewSubscriberAction::Affiliate,
            (10,_,Some(true)) => BrewSubscriberAction::Deaffiliate,
            _ => return false,
        };
        {
            let mut state=self.config.state_write();
            match action {
                BrewSubscriberAction::Affiliate=>state.subscribers.affiliate(issi,909001),
                BrewSubscriberAction::Deaffiliate=>state.subscribers.deaffiliate(issi,909001),
                _=>unreachable!(),
            }
        }
        tracing::info!("DGNA LAB membership issi={} gssi=909001 action={:?}",issi,action);
        self.handle_subscriber_update(queue,MmSubscriberUpdate {issi,groups:vec![909001],action});
        true
    }

'''
replace(cc,'    fn is_dgna_facch_receiver(call: &ActiveCall, dest: u32) -> bool {',
        method+'    fn is_dgna_facch_receiver(call: &ActiveCall, dest: u32) -> bool {')

# Reuse the existing real U-SETUP builder, without copying unrelated test cases.
existing=(SOURCE/'crates/tetra-entities/tests/test_tpi_dinfo_llc.rs').read_text()
prefix=existing[:existing.index('\n#[test]')]
test=r'''
use tetra_entities::cmce::subentities::ss_bs::LabAck;
use tetra_entities::MessageQueue;

fn ack(kind:u8)->LabAck {
    LabAck {kind,gssi:909001,result:1,attached:if kind==8 {Some(true)} else {None},
            complete:if kind==10 {Some(true)} else {None}}
}

#[test]
fn successful_dgna_ack_enables_voice_and_facch_duplicate_ack_does_not_leak_listener() {
    let test=ComponentTest::new(StackMode::Bs,None);
    test.config.state_write().subscribers.register(2503492);
    test.config.state_write().subscribers.register(2501206);
    test.config.state_write().subscribers.affiliate(2503492,2501206);
    let mut cc=CcBsSubentity::new(test.config.clone());
    let mut q=MessageQueue::new();
    cc.handle_subscriber_update(&mut q,MmSubscriberUpdate {issi:2503492,groups:vec![2501206],action:BrewSubscriberAction::Affiliate});
    cc.route_xx_deliver(&mut q,build_u_setup_msg(2501206,909001));
    assert!(q.pop_front().is_none(),"Unattached DGNA group must initially reject the call");
    assert!(cc.handle_dgna_lab_ack(&mut q,2503492,&ack(8)));
    assert!(cc.handle_dgna_lab_ack(&mut q,2503492,&ack(8)));
    assert!(test.config.state_read().subscribers.has_group_members(909001));
    cc.route_xx_deliver(&mut q,build_u_setup_msg(2501206,909001));
    assert!(q.pop_front().is_some(),"ACK must make real U-SETUP start a call");
    q=MessageQueue::new();
    assert_eq!(cc.send_dgna_facch_lab(&mut q,2503492,909001,"LAB F1",1).unwrap(),139);
    let SapMsgInner::LcmcMleUnitdataReq(p)=q.pop_front().unwrap().msg else {panic!()};
    assert!(p.stealing_permission);
    assert!(matches!(p.layer2service,tetra_core::Layer2Service::Unacknowledged));
    assert_eq!(p.main_address.ssi,2503492);
    assert_eq!(p.main_address.ssi_type,SsiType::Issi);
    assert_eq!(p.chan_alloc.unwrap().timeslots.iter().filter(|&&b|b).count(),1);
    assert!(q.pop_front().is_none());
    assert!(cc.handle_dgna_lab_ack(&mut q,2503492,&ack(10)));
    assert!(!test.config.state_read().subscribers.has_group_members(909001));
    assert!(test.config.state_read().subscribers.has_group_members(2501206));
    q=MessageQueue::new();
    cc.route_xx_deliver(&mut q,build_u_setup_msg(2501206,909001));
    assert!(q.pop_front().is_none(),"Duplicate ASSIGN ACK must not leave a leaked listener after DEASSIGN");
}

#[test]
fn rejected_unattached_incomplete_or_foreign_ack_never_adds_lab_listener() {
    let test=ComponentTest::new(StackMode::Bs,None);
    test.config.state_write().subscribers.register(2503492);
    let mut cc=CcBsSubentity::new(test.config.clone());let mut q=MessageQueue::new();
    let mut rejected=ack(8);rejected.result=0;
    assert!(!cc.handle_dgna_lab_ack(&mut q,2503492,&rejected));
    let mut unattached=ack(8);unattached.attached=Some(false);
    assert!(!cc.handle_dgna_lab_ack(&mut q,2503492,&unattached));
    let mut wrong=ack(8);wrong.gssi=2501206;
    assert!(!cc.handle_dgna_lab_ack(&mut q,2503492,&wrong));
    let mut incomplete=ack(10);incomplete.complete=Some(false);
    assert!(!cc.handle_dgna_lab_ack(&mut q,2503492,&incomplete));
    assert!(!cc.handle_dgna_lab_ack(&mut q,1234,&ack(8)));
    assert!(!cc.handle_dgna_lab_ack(&mut q,2501206,&ack(8)));
    assert!(!test.config.state_read().subscribers.has_group_members(909001));
    assert!(q.pop_front().is_none());
}
'''
test_path=SOURCE/'crates/tetra-entities/tests/test_dgna_affiliation.rs'
test_path.write_text(prefix+test)
script=ROOT/'build-facch-remote.sh'
replace(script,'--lib --test test_dgna_lab','--lib --test test_dgna_affiliation --test test_dgna_lab')
changed=[];diff=[]
for p in sorted(SOURCE.rglob('*')):
    if not p.is_file():continue
    name=str(p.relative_to(SOURCE));old=BASE/name
    if not old.exists() or old.read_bytes()!=p.read_bytes():
        changed.append(name)
        diff.extend(difflib.unified_diff(old.read_text().splitlines(True) if old.exists() else [],
                                       p.read_text().splitlines(True),fromfile='a/'+name,tofile='b/'+name))
panel_base=ROOT/'tetra_dash_dgna.py';panel=ROOT/'tetra_dash_dgna_facch.py'
diff.extend(difflib.unified_diff(panel_base.read_text().splitlines(True),panel.read_text().splitlines(True),
                               fromfile='a/tetra_dash_dgna.py',tofile='b/tetra_dash_dgna.py'))
(ROOT/'dgna-facch.patch').write_text(''.join(diff))
manifest={str(p.relative_to(SOURCE)):hashlib.sha256(p.read_bytes()).hexdigest() for p in SOURCE.rglob('*') if p.is_file()}
(ROOT/'facch-source-manifest.json').write_text(json.dumps(manifest,indent=2))
for p in [cc,ss,cmce,test_path,script]:shutil.chown(p,user='claude',group='claude')
print(json.dumps({'changed_source_files':changed,'fix':'Successful DGNA ACK updates real group membership and CC listeners; DEASSIGN removes only909001',
                  'v1_preserved':str(archive),'rf_sent':False},indent=2))
