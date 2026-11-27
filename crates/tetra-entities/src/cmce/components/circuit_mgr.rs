use std::collections::{HashSet, VecDeque};

use tetra_core::{Direction, TdmaTime, TimeslotAllocator, TimeslotOwner, frames, multiframes};
use tetra_pdus::cmce::structs::cmce_circuit::CmceCircuit;
use tetra_saps::{
    control::enums::{circuit_mode_type::CircuitModeType, communication_type::CommunicationType},
    lcmc::CallId,
};

const D_SETUP_REPEATS: i32 = 1;
const LATE_ENTRY_INTERVAL_TIMESLOTS: i32 = multiframes!(5);

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CircuitErr {
    NoCircuitFree,
    CircuitAlreadyInUse,
    CircuitNotActive,
}

#[cfg(test)]
mod activity_tests {
    use super::*;

    const TIMEOUT: i32 = 6 * 60 * 18 * 4;

    fn closes(tasks: Option<Vec<CircuitMgrCmd>>) -> Vec<u16> {
        tasks
            .unwrap_or_default()
            .into_iter()
            .filter_map(|task| match task {
                CircuitMgrCmd::SendClose(id, _) => Some(id),
                _ => None,
            })
            .collect()
    }

    #[test]
    fn inactivity_requests_one_owner_driven_close() {
        let mut mgr = CircuitMgr::new();
        let c = mgr.allocate_circuit(Direction::Both, CommunicationType::P2Mp).unwrap().clone();
        let idle = c.ts_created.add_timeslots(TIMEOUT + 4);
        assert_eq!(closes(mgr.tick_start(idle)), vec![c.call_id]);
        assert!(
            mgr.is_active_dir(c.ts, Direction::Dl),
            "owner must transmit D-RELEASE before closing"
        );
        assert!(closes(mgr.tick_start(idle.add_timeslots(4))).is_empty());
        assert!(!mgr.record_activity(Direction::Dl, c.ts, c.usage), "expiry already handed to owner");
        mgr.close_circuit(c.direction, c.ts).unwrap();
        assert!(!mgr.is_active_dir(c.ts, Direction::Dl));
    }

    #[test]
    fn stale_usage_cannot_renew_reallocated_slot() {
        let mut mgr = CircuitMgr::new();
        let old = mgr.allocate_circuit(Direction::Both, CommunicationType::P2Mp).unwrap().clone();
        mgr.close_circuit(Direction::Both, old.ts).unwrap();
        let new = mgr.allocate_circuit(Direction::Both, CommunicationType::P2Mp).unwrap().clone();
        mgr.tick_start(new.ts_created.add_timeslots(TIMEOUT - 4));
        assert!(!mgr.record_activity(Direction::Dl, old.ts, old.usage));
        assert!(!mgr.record_activity(Direction::Dl, 0, new.usage));
        assert_eq!(closes(mgr.tick_start(new.ts_created.add_timeslots(TIMEOUT + 4))), vec![new.call_id]);
    }

    #[test]
    fn uplink_only_activity_does_not_renew_downlink_on_same_slot() {
        let mut mgr = CircuitMgr::new();
        let dl = mgr.allocate_circuit(Direction::Dl, CommunicationType::P2Mp).unwrap().clone();
        let ul = mgr.allocate_circuit(Direction::Ul, CommunicationType::P2Mp).unwrap().clone();
        assert_eq!(dl.ts, ul.ts);
        mgr.tick_start(dl.ts_created.add_timeslots(TIMEOUT - 4));
        assert!(mgr.record_activity(Direction::Ul, ul.ts, ul.usage));
        assert_eq!(closes(mgr.tick_start(dl.ts_created.add_timeslots(TIMEOUT + 4))), vec![dl.call_id]);
    }

    #[test]
    fn voice_renews_inactivity_without_moving_late_entry_clock() {
        let mut mgr = CircuitMgr::new();
        let c = mgr.allocate_circuit(Direction::Both, CommunicationType::P2Mp).unwrap().clone();
        mgr.tick_start(c.ts_created.add_timeslots(TIMEOUT - 4));
        assert!(mgr.record_activity(Direction::Dl, c.ts, c.usage));
        assert!(closes(mgr.tick_start(c.ts_created.add_timeslots(TIMEOUT + 4))).is_empty());
        assert_eq!(mgr.dl[c.ts as usize - 1].as_ref().unwrap().ts_created, c.ts_created);
        assert_eq!(closes(mgr.tick_start(c.ts_created.add_timeslots(2 * TIMEOUT + 4))), vec![c.call_id]);
    }
}

pub enum CircuitMgrCmd {
    SendDSetup(CallId, u8, u8), // call id, usage number, timeslot
    SendClose(CallId, CmceCircuit),
}

pub struct CircuitMgr {
    pub dltime: TdmaTime,

    /// Holds any Dl and Dl+Ul circuits
    pub dl: [Option<CmceCircuit>; 4],
    /// Holds any Ul-only circuits, with no recipients on this cell
    pub ul_only: [Option<CmceCircuit>; 4],

    /// Voice activity is separate from creation time, which also drives late entry.
    dl_activity: [Option<TdmaTime>; 4],
    ul_only_activity: [Option<TdmaTime>; 4],
    /// CMCE owns teardown; request expiry once while its D-RELEASE drains.
    expiry_requested: HashSet<CallId>,

    /// Data blocks queued to be transmitted, per timeslot
    pub tx_data: [VecDeque<Vec<u8>>; 4],

    /// 14-bit call identifier. Zero value is reserved.
    pub next_call_identifier: u16,
    /// 5-bit usage number. Values 0-3 are reserved.
    pub next_usage_number: u8,
}

impl CircuitMgr {
    pub fn new() -> Self {
        Self {
            dltime: TdmaTime::default(),
            dl: [None, None, None, None],
            ul_only: [None, None, None, None],
            dl_activity: [None; 4],
            ul_only_activity: [None; 4],
            expiry_requested: HashSet::new(),
            tx_data: [VecDeque::new(), VecDeque::new(), VecDeque::new(), VecDeque::new()],
            next_call_identifier: 4,
            next_usage_number: 4,
        }
    }

    /// Checks if a circuit is active on the given timeslot
    /// Returns (dl_active, ul_active)
    pub fn is_active(&self, ts: u8) -> (bool, bool) {
        match &self.dl[ts as usize - 1] {
            Some(dl) => {
                if dl.direction == Direction::Both {
                    (true, true)
                } else {
                    (true, self.ul_only[ts as usize - 1].is_some())
                }
            }
            None => (false, self.ul_only[ts as usize - 1].is_some()),
        }
    }

    /// Checks if a circuit is active on the given timeslot and direction
    /// Direction must be Dl or Ul
    pub fn is_active_dir(&self, ts: u8, dir: Direction) -> bool {
        match dir {
            Direction::Dl => self.dl[ts as usize - 1].is_some(),
            Direction::Ul => {
                let dl_is_both = if let Some(dl) = &self.dl[ts as usize - 1] {
                    assert!(self.ul_only[ts as usize - 1].is_none());
                    dl.direction == Direction::Both
                } else {
                    false
                };
                self.ul_only[ts as usize - 1].is_some() || dl_is_both
            }

            _ => panic!("can only use with specific ul/dl direction"),
        }
    }

    /// Gets the usage number of an active circuit, (Option<dl_usage>, Option<ul_usage>)
    pub fn get_usage(&self, ts: u8) -> (Option<u8>, Option<u8>) {
        let (dl_usage, dl_is_both) = if let Some(dl) = &self.dl[ts as usize - 1] {
            (Some(dl.usage), dl.direction == Direction::Both)
        } else {
            (None, false)
        };
        let ul_usage = if dl_is_both {
            assert!(self.ul_only[ts as usize - 1].is_none());
            dl_usage
        } else if let Some(ul) = &self.ul_only[ts as usize - 1] {
            Some(ul.usage)
        } else {
            None
        };
        (dl_usage, ul_usage)
    }

    pub fn get_next_call_id(&mut self) -> CallId {
        let call_id = self.next_call_identifier;
        self.next_call_identifier += 1;
        if self.next_call_identifier > 0x3FF {
            self.next_call_identifier = 1; // Wrap around, skip reserved zero value
        }
        call_id
    }

    pub fn get_next_usage_number(&mut self) -> u8 {
        let usage = self.next_usage_number;
        self.next_usage_number += 1;
        if self.next_usage_number > 63 {
            self.next_usage_number = 4; // Wrap around, skip reserved values
        }
        usage
    }

    /// Finds a free timeslot for the given direction (Ul, Dl or Both)
    fn get_free_ts(&self, dir: Direction) -> Result<u8, CircuitErr> {
        // TODO FIXME we may do a bit smarter allocation here
        for ts in 2..=4 {
            let (dl_active, ul_active) = self.is_active(ts);
            match (dir, dl_active, ul_active) {
                (Direction::Dl, false, _) => return Ok(ts),
                (Direction::Ul, false, false) => return Ok(ts),
                (Direction::Ul, true, false) => {
                    // Check if dl circuit covers Dl+Ul
                    let dl = self.dl[ts as usize - 1].as_ref().unwrap();
                    if dl.direction != Direction::Both {
                        return Ok(ts);
                    }
                }
                (Direction::Both, false, false) => return Ok(ts),
                _ => {}
            }
        }
        Err(CircuitErr::NoCircuitFree)
    }

    pub fn allocate_circuit(&mut self, dir: Direction, comm_type: CommunicationType) -> Result<&CmceCircuit, CircuitErr> {
        // Get timeslot, call_id and usage
        let ts = self.get_free_ts(dir)?;
        let call_id = self.get_next_call_id();
        let usage = self.get_next_usage_number();

        // Create circuit
        let circuit = CmceCircuit {
            ts_created: self.dltime,
            direction: dir,
            ts,
            call_id,
            usage,
            circuit_mode: CircuitModeType::TchS, // TODO: only speech supported for now
            // endpoint_id: 0, // TODO, we don't use endpoints as of yet
            comm_type,
            simplex_duplex: false,   // TODO, simplex only for now
            speech_service: Some(0), // TODO, only TETRA encoded speech for now
            etee_encrypted: false,   // TODO, no encryption for now
        };

        // Register circuit and return
        Ok(self.open_circuit(dir, circuit)?)
    }

    /// Allocate circuit using centralized timeslot allocator
    pub fn allocate_circuit_with_allocator(
        &mut self,
        dir: Direction,
        comm_type: CommunicationType,
        timeslot_alloc: &mut TimeslotAllocator,
        owner: TimeslotOwner,
    ) -> Result<&CmceCircuit, CircuitErr> {
        // Get timeslot from centralized allocator
        let ts = timeslot_alloc.allocate_any(owner).ok_or(CircuitErr::NoCircuitFree)?;

        let call_id = self.get_next_call_id();
        let usage = self.get_next_usage_number();

        // Create circuit
        let circuit = CmceCircuit {
            ts_created: self.dltime,
            direction: dir,
            ts,
            call_id,
            usage,
            circuit_mode: CircuitModeType::TchS,
            comm_type,
            simplex_duplex: false,
            speech_service: Some(0),
            etee_encrypted: false,
        };

        // Register circuit and return
        Ok(self.open_circuit(dir, circuit)?)
    }

    /// Closes any active circuits for given timeslot and direction.
    /// Returns the CmceCircuit
    /// When direction is Both, closes both directions
    pub fn close_circuit(&mut self, dir: Direction, ts: u8) -> Result<CmceCircuit, CircuitErr> {
        match dir {
            Direction::Dl | Direction::Both => {
                self.tx_data[ts as usize - 1].clear();
                if dir == Direction::Both && self.ul_only[ts as usize - 1].is_some() {
                    tracing::warn!("Closing Dl+Ul circuit on ts {} while Ul-only circuit exists", ts);
                }
                let circuit = self.dl[ts as usize - 1].take();
                self.dl_activity[ts as usize - 1] = None;
                if let Some(circuit) = &circuit {
                    self.expiry_requested.remove(&circuit.call_id);
                }
                circuit.ok_or(CircuitErr::CircuitNotActive)
            }
            Direction::Ul => {
                let circuit = self.ul_only[ts as usize - 1].take();
                self.ul_only_activity[ts as usize - 1] = None;
                if let Some(circuit) = &circuit {
                    self.expiry_requested.remove(&circuit.call_id);
                }
                circuit.ok_or(CircuitErr::CircuitNotActive)
            }
            _ => panic!(),
        }
    }

    /// Creates a new circuit on the given direction and timeslot
    /// This channel should be free, if not, warnings will be issued and existing circuit will be closed first
    /// Consumes the circuit but returns a reference
    fn open_circuit(&mut self, dir: Direction, circuit: CmceCircuit) -> Result<&CmceCircuit, CircuitErr> {
        // Sanity check, close circuit and issue warning if exists
        let ts = circuit.ts;
        let (dl_active, ul_active) = self.is_active(ts);
        if dir.includes_dl() && dl_active {
            return Err(CircuitErr::CircuitAlreadyInUse);
        }
        if dir.includes_ul() && ul_active {
            return Err(CircuitErr::CircuitAlreadyInUse);
        }

        match dir {
            Direction::Dl | Direction::Both => {
                if !self.tx_data[ts as usize - 1].is_empty() {
                    tracing::warn!("CircuitMgr::create had pending tx_data on Dl {}", ts);
                    self.tx_data[ts as usize - 1].clear();
                }
                self.expiry_requested.remove(&circuit.call_id);
                self.dl_activity[ts as usize - 1] = Some(self.dltime);
                self.dl[ts as usize - 1] = Some(circuit);
                Ok(self.dl[ts as usize - 1].as_ref().unwrap())
            }
            Direction::Ul => {
                self.expiry_requested.remove(&circuit.call_id);
                self.ul_only_activity[ts as usize - 1] = Some(self.dltime);
                self.ul_only[ts as usize - 1] = Some(circuit);
                Ok(self.ul_only[ts as usize - 1].as_ref().unwrap())
            }
            _ => panic!(),
        }
    }

    /// Put a block in the queue for transmission on an associated channel
    pub fn put_block(&mut self, ts: u8, block: Vec<u8>) -> Result<(), CircuitErr> {
        if !self.is_active_dir(ts, Direction::Dl) {
            Err(CircuitErr::CircuitNotActive)
        } else {
            self.tx_data[ts as usize - 1].push_back(block);
            Ok(())
        }
    }

    /// Take a to-be-transmitted block from the queue
    pub fn take_block(&mut self, ts: u8) -> Result<Option<Vec<u8>>, CircuitErr> {
        if !self.is_active_dir(ts, Direction::Dl) {
            return Err(CircuitErr::CircuitNotActive);
        } else {
            Ok(self.tx_data[ts as usize - 1].pop_front())
        }
    }

    /// Refresh only the allocation that accepted voice, not a newer user of the slot.
    pub fn record_activity(&mut self, dir: Direction, ts: u8, usage: u8) -> bool {
        if !(1..=4).contains(&ts) || !matches!(dir, Direction::Dl | Direction::Ul) {
            return false;
        }
        let idx = ts as usize - 1;
        if let Some(circuit) = &self.dl[idx] {
            if circuit.usage == usage && (dir == Direction::Dl || circuit.direction == Direction::Both) {
                if self.expiry_requested.contains(&circuit.call_id) {
                    return false;
                }
                self.dl_activity[idx] = Some(self.dltime);
                return true;
            }
        }
        if dir == Direction::Ul {
            if let Some(circuit) = &self.ul_only[idx] {
                if circuit.usage == usage && !self.expiry_requested.contains(&circuit.call_id) {
                    self.ul_only_activity[idx] = Some(self.dltime);
                    return true;
                }
            }
        }
        false
    }

    /// Request cleanup after six minutes without accepted voice. Busy circuits can
    /// outlive their original allocation across speaker changes. CMCE performs the
    /// actual close so UMAC, Brew and the timeslot allocator stay in sync.
    fn close_expired_circuits(&mut self, mut tasks: Option<Vec<CircuitMgrCmd>>) -> Option<Vec<CircuitMgrCmd>> {
        const CIRCUIT_INACTIVITY_TIMESLOTS: i32 = 6 * 60 * 18 * 4;
        let mut to_close = Vec::new();
        for (circuits, activity) in [(&self.dl, &self.dl_activity), (&self.ul_only, &self.ul_only_activity)] {
            for (idx, circuit) in circuits.iter().enumerate() {
                if let Some(circuit) = circuit {
                    let last_activity = activity[idx].unwrap_or(circuit.ts_created);
                    if last_activity.age(self.dltime) > CIRCUIT_INACTIVITY_TIMESLOTS && !self.expiry_requested.contains(&circuit.call_id) {
                        to_close.push(circuit.clone());
                    }
                }
            }
        }
        for circuit in to_close {
            self.expiry_requested.insert(circuit.call_id);
            tasks
                .get_or_insert_with(Vec::new)
                .push(CircuitMgrCmd::SendClose(circuit.call_id, circuit));
        }
        tasks
    }

    pub fn tick_start(&mut self, dltime: TdmaTime) -> Option<Vec<CircuitMgrCmd>> {
        self.dltime = dltime;
        let mut tasks = None;

        if dltime.t == 1 {
            // First, close any expired circuits
            tasks = self.close_expired_circuits(tasks);

            // Next, go through channels, see if D-SETUPs need to be sent
            // Late entry: resend D-SETUP every 5 seconds
            for circuit in self.dl.iter() {
                if let Some(circuit) = circuit {
                    if self.expiry_requested.contains(&circuit.call_id) {
                        continue;
                    }
                    let age = circuit.ts_created.age(dltime);

                    // Send D-SETUP for the initial frame + 1 backup frame after circuit creation.
                    // Matches ETSI Annex D Figure D.2: 1 initial + 1 back-up on MCCH.
                    if age < frames!(D_SETUP_REPEATS) {
                        tracing::debug!(
                            "CircuitMgr: Sending initial D-SETUP backup for circuit {:?} (age {} frames)",
                            circuit,
                            age
                        );
                        tasks
                            .get_or_insert_with(Vec::new)
                            .push(CircuitMgrCmd::SendDSetup(circuit.call_id, circuit.usage, circuit.ts));
                    }
                    // Late entry: resend every 5 seconds.
                    // Compare in frames (age/4) since tick_start only fires on t==1
                    // but ts_created may have any timeslot value.
                    else if (age / 4) % (LATE_ENTRY_INTERVAL_TIMESLOTS / 4) == 0 {
                        tracing::debug!(
                            "CircuitMgr: Sending late-entry D-SETUP for circuit {:?} (age {} frames)",
                            circuit,
                            age
                        );
                        tasks
                            .get_or_insert_with(Vec::new)
                            .push(CircuitMgrCmd::SendDSetup(circuit.call_id, circuit.usage, circuit.ts));
                    }
                }
            }
            return tasks;
        }
        None
    }
}
