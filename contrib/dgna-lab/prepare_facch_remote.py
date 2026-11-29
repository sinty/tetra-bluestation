"""Prepare an isolated DGNA/FACCH source copy on tetrabs-2; never start RF here."""
import ast
import difflib
import hashlib
import json
from pathlib import Path
import shutil

ROOT = Path('/home/claude/tetra-callsign-lab/20261128-01a220e2')
BASE = Path('/tmp/tpi-local-source')
SOURCE = ROOT / 'source-dgna-facch'


def replace(path, before, after):
    text = path.read_text()
    if text.count(before) != 1:
        raise RuntimeError(f'Expected one anchor in {path}: {before[:70]}')
    path.write_text(text.replace(before, after))


if SOURCE.exists():
    raise RuntimeError('FACCH source already exists; inspect before preparing again')
manifest = {str(p.relative_to(BASE)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in BASE.rglob('*') if p.is_file() and '.git' not in p.parts}
(ROOT / 'facch-base-manifest.json').write_text(json.dumps(manifest, indent=2))
shutil.copytree(BASE, SOURCE, ignore=shutil.ignore_patterns('.git', 'target'))

cc = SOURCE / 'crates/tetra-entities/src/cmce/subentities/cc_bs.rs'
method = r'''
    fn is_dgna_facch_receiver(call: &ActiveCall, dest: u32) -> bool {
        call.dest_gssi == 909001 && call.tx_active && call.hangtime_start.is_none()
            && [2501206,2503492].contains(&call.source_issi) && call.source_issi != dest
            && (2..=4).contains(&call.ts) && matches!(call.origin, CallOrigin::Local { .. })
    }

    /// Isolated lab: one individually addressed DGNA assignment on the live call's STCH.
    pub fn send_dgna_facch_lab(&self, queue: &mut MessageQueue, dest: u32,
                              gssi: u32, name: &str, mode: u8) -> Result<usize, &'static str> {
        if self.config.config().brew.is_some() { return Err("Brew must be disabled"); }
        if gssi != 909001 || ![2501206,2503492].contains(&dest) {
            return Err("Only laboratory radios and GSSI909001 are allowed");
        }
        if !self.config.state_read().subscribers.is_registered(dest) {
            return Err("Receiver is not registered");
        }
        if !self.subscriber_groups.get(&dest).is_some_and(|groups| groups.contains(&gssi)) {
            return Err("Receiver is not affiliated to laboratory group");
        }
        let mut calls = self.active_calls.iter().filter(|(_, call)| Self::is_dgna_facch_receiver(call,dest));
        let Some((&id, call)) = calls.next() else { return Err("No active laboratory voice call for receiver"); };
        if calls.next().is_some() { return Err("Ambiguous laboratory calls"); }
        let sdu = super::ss_bs::build_dgna_lab(gssi,name,false,mode)?;
        let len = sdu.get_len();
        tracing::info!("DGNA FACCH LAB TX call_id={} source={} dest={} gssi={} ts={} mode={} name={:?} bits={}",
            id,call.source_issi,dest,gssi,call.ts,mode,name,sdu.dump_bin());
        // Use the same unacknowledged STCH transport as existing call signalling.
        // DGNA's own ASSIGN ACK is the application-level confirmation.
        queue.push_back(Self::build_sapmsg_stealing(sdu,TetraAddress::new(dest,SsiType::Issi),call.ts));
        Ok(len)
    }

'''
replace(cc, '    pub fn tick_start(&mut self, queue: &mut MessageQueue, dltime: TdmaTime) {',
        method + '    pub fn tick_start(&mut self, queue: &mut MessageQueue, dltime: TdmaTime) {')
with cc.open('a') as f:
    f.write(r'''
#[cfg(test)]
mod dgna_facch_guard_tests {
    use super::*;
    fn voice_call() -> ActiveCall {
        ActiveCall { origin: CallOrigin::Local {caller_addr:TetraAddress::new(2501206,SsiType::Issi)},
            dest_gssi:909001,source_issi:2501206,ts:3,usage:4,tx_active:true,
            timer_refreshed:TdmaTime::default(),hangtime_start:None,brew_uuid:None }
    }
    #[test]
    fn dgna_facch_only_targets_listener_of_active_local_lab_voice() {
        let call=voice_call();
        assert!(CcBsSubentity::is_dgna_facch_receiver(&call,2503492));
        assert!(!CcBsSubentity::is_dgna_facch_receiver(&call,2501206));
        let mut hang=call.clone();hang.hangtime_start=Some(TdmaTime::default());
        assert!(!CcBsSubentity::is_dgna_facch_receiver(&hang,2503492));
        let mut idle=call.clone();idle.tx_active=false;
        assert!(!CcBsSubentity::is_dgna_facch_receiver(&idle,2503492));
        let mut normal=call.clone();normal.dest_gssi=2501206;
        assert!(!CcBsSubentity::is_dgna_facch_receiver(&normal,2503492));
        let mut foreign=call.clone();foreign.source_issi=1234;
        assert!(!CcBsSubentity::is_dgna_facch_receiver(&foreign,2503492));
        let mut network=call.clone();network.origin=CallOrigin::Network {brew_uuid:uuid::Uuid::nil()};
        assert!(!CcBsSubentity::is_dgna_facch_receiver(&network,2503492));
        for ts in [0,1,5] {
            let mut invalid=call.clone();invalid.ts=ts;
            assert!(!CcBsSubentity::is_dgna_facch_receiver(&invalid,2503492));
        }
    }
}
''')

commands = SOURCE / 'crates/tetra-entities/src/net_control/commands.rs'
anchor = '    DgnaLab { handle: u32, dest_issi: u32, gssi: u32, name: String, remove: bool, attachment_mode: u8 },'
replace(commands, anchor, anchor + '\n    DgnaLabFacch { handle: u32, dest_issi: u32, gssi: u32, name: String, attachment_mode: u8 },')
worker = SOURCE / 'crates/tetra-entities/src/net_control/worker.rs'
anchor = '            ControlCommand::DgnaLab { .. } => TetraEntity::Cmce,'
replace(worker, anchor, anchor + '\n            ControlCommand::DgnaLabFacch { .. } => TetraEntity::Cmce,')
cmce = SOURCE / 'crates/tetra-entities/src/cmce/cmce_bs.rs'
anchor = '                    ControlCommand::DgnaLab { handle, dest_issi, gssi, name, remove, attachment_mode } => {'
replacement = '''                    ControlCommand::DgnaLabFacch { handle, dest_issi, gssi, name, attachment_mode } => {
                        let result = self.cc.send_dgna_facch_lab(queue,dest_issi,gssi,&name,attachment_mode);
                        let (queued,detail) = match result {
                            Ok(bits) => (true,format!("FACCH queued {} bits; DGNA application ACK still required",bits)),
                            Err(error) => (false,error.to_string()),
                        };
                        cep.respond(ControlResponse::DgnaLabResponse {handle,queued,detail});
                    }
'''
replace(cmce, anchor, replacement + anchor)

panel_base = ROOT / 'tetra_dash_dgna.py'
panel = ROOT / 'tetra_dash_dgna_facch.py'
shutil.copy2(panel_base, panel)
replace(panel, '    fut = asyncio.get_running_loop().create_future()\n    STATE.pending[handle] = fut\n    try:\n        await STATE.control_ws.send(json.dumps(cmd).encode())\n        body = await asyncio.wait_for(fut, timeout=10)\n        return {"ok": bool(body.get("queued")), **body}',
'''    if req.get("facch"):
        if req.get("remove"):
            return {"ok": False, "error": "FACCH removal not permitted; remove while idle"}
        fields = cmd["DgnaLab"]
        fields.pop("remove")
        cmd = {"DgnaLabFacch": fields}
    fut = asyncio.get_running_loop().create_future()
    STATE.pending[handle] = fut
    try:
        await STATE.control_ws.send(json.dumps(cmd).encode())
        body = await asyncio.wait_for(fut, timeout=10)
        return {"ok": bool(body.get("queued")), **body}''')
replace(panel, '        "type": "snapshot",', '        "type": "snapshot",\n        "dgna_facch_lab": True,')
ast.parse(panel.read_text())

build = r'''#!/usr/bin/env bash
set -euo pipefail
LAB=/home/claude/tetra-callsign-lab/20261128-01a220e2
export PATH=/home/claude/.cargo/bin:$PATH
export CARGO_TARGET_DIR=/tmp/tpi-local-target
export CARGO_BUILD_JOBS=2
export CARGO_NET_OFFLINE=true
cd "$LAB/source-dgna-facch"
exec > >(tee "$LAB/build-facch.log") 2>&1
trap 'code=$?; echo "$code" > "$LAB/build-facch.exit"' EXIT
cargo test --release --locked --offline -p tetra-entities --lib --test test_dgna_lab --test test_tpi_dinfo_llc --test test_tpi_facch --test test_circuit_activity --test test_umac_bs
cargo build --release --locked --offline -p bluestation-bs
install -m 0755 "$CARGO_TARGET_DIR/release/bluestation-bs" "$LAB/bluestation-bs-dgna-facch"
sha256sum "$LAB/bluestation-bs-dgna-facch"
'''
(ROOT / 'build-facch-remote.sh').write_text(build)
diff = []
for p in [cc, commands, worker, cmce]:
    name = str(p.relative_to(SOURCE))
    diff.extend(difflib.unified_diff((BASE/name).read_text().splitlines(True),
                                   p.read_text().splitlines(True),fromfile='a/'+name,tofile='b/'+name))
diff.extend(difflib.unified_diff(panel_base.read_text().splitlines(True),panel.read_text().splitlines(True),
                               fromfile='a/tetra_dash_dgna.py',tofile='b/tetra_dash_dgna.py'))
(ROOT / 'dgna-facch.patch').write_text(''.join(diff))
after = {str(p.relative_to(SOURCE)): hashlib.sha256(p.read_bytes()).hexdigest()
         for p in SOURCE.rglob('*') if p.is_file()}
(ROOT / 'facch-source-manifest.json').write_text(json.dumps(after,indent=2))
for p in [SOURCE, *SOURCE.rglob('*'), panel, ROOT/'build-facch-remote.sh']:
    shutil.chown(p,user='claude',group='claude')
print(json.dumps({'prepared':str(SOURCE),'changed_rust_files':4,'new_control_command':'DgnaLabFacch',
                  'production_untouched':True,'rf_sent':False},indent=2))
