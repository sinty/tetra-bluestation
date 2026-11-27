mod common;

use std::time::Duration;

use tetra_config::bluestation::{CfgBrew, StackMode};
use tetra_core::{Sap, TdmaTime, tetra_entities::TetraEntity};
use tetra_entities::umac::umac_bs::UmacBs;
use tetra_entities::{llc::llc_bs_ms::Llc, mle::mle_bs::MleBs};
use tetra_pdus::cmce::{enums::call_timeout::CallTimeout, pdus::d_info::DInfo};
use tetra_saps::{
    SapMsg, SapMsgInner,
    control::{
        brew::{BrewSubscriberAction, MmSubscriberUpdate},
        call_control::CallControl,
    },
    tmd::{TmdCircuitDataInd, TmdCircuitDataReq},
    tmv::enums::logical_chans::LogicalChannel,
};

use common::ComponentTest;

const GSSI: u32 = 2501;

fn setup() -> ComponentTest {
    setup_components(true)
}

fn setup_components(with_umac: bool) -> ComponentTest {
    let mut config = ComponentTest::get_default_test_config(StackMode::Bs);
    config.brew = Some(CfgBrew {
        host: "test.invalid".into(),
        port: 443,
        tls: false,
        username: None,
        password: None,
        reconnect_delay: Duration::from_secs(1),
        jitter_initial_latency_frames: 0,
        feature_sds_enabled: false,
        whitelisted_ssis: None,
    });
    let mut test = ComponentTest::from_config(config, Some(TdmaTime::default()));
    let mut components = vec![TetraEntity::Cmce];
    let mut sinks = vec![TetraEntity::Mle, TetraEntity::Lmac, TetraEntity::Brew];
    if with_umac {
        components.push(TetraEntity::Umac);
    } else {
        sinks.push(TetraEntity::Umac);
    }
    test.populate_entities(components, sinks);
    test.submit_message(SapMsg {
        sap: Sap::Control,
        src: TetraEntity::Mm,
        dest: TetraEntity::Cmce,
        msg: SapMsgInner::MmSubscriberUpdate(MmSubscriberUpdate {
            issi: 2501206,
            groups: vec![GSSI],
            action: BrewSubscriberAction::Affiliate,
        }),
    });
    test.run_stack(Some(1));
    test.dump_sinks();
    test
}

fn control(test: &mut ComponentTest, event: CallControl) {
    test.submit_message(SapMsg {
        sap: Sap::Control,
        src: TetraEntity::Brew,
        dest: TetraEntity::Cmce,
        msg: SapMsgInner::CmceCallControl(event),
    });
    test.run_stack(Some(1));
}

fn start(test: &mut ComponentTest, uuid: uuid::Uuid, speaker: u32) -> (u16, u8) {
    control(
        test,
        CallControl::NetworkCallStart {
            brew_uuid: uuid,
            source_issi: speaker,
            dest_gssi: GSSI,
            priority: 1,
        },
    );
    test.dump_sinks()
        .into_iter()
        .find_map(|msg| match msg.msg {
            SapMsgInner::CmceCallControl(CallControl::NetworkCallReady { call_id, ts, .. }) => Some((call_id, ts)),
            _ => None,
        })
        .expect("network call should allocate a circuit")
}

fn feed_voice(test: &mut ComponentTest, ts: u8, frames: usize) -> usize {
    let mut renewals = 0;
    for _ in 0..frames {
        test.submit_message(SapMsg {
            sap: Sap::TmdSap,
            src: TetraEntity::Brew,
            dest: TetraEntity::Umac,
            msg: SapMsgInner::TmdCircuitDataReq(TmdCircuitDataReq { ts, data: vec![0; 35] }),
        });
        test.run_stack(Some(4));
        for msg in test.dump_sinks() {
            if let SapMsgInner::LcmcMleUnitdataReq(prim) = msg.msg {
                let mut sdu = prim.sdu.clone();
                if let Ok(info) = DInfo::from_bitbuf(&mut sdu) {
                    assert!(info.reset_call_time_out_timer_t310_);
                    assert_eq!(info.call_time_out, Some(CallTimeout::T5m as u64));
                    assert!(prim.stealing_permission, "renewal must reach radios on the traffic channel");
                    assert!(prim.sdu.get_len() <= 46, "renewal exceeds a half-slot with signalling headers");
                    renewals += 1;
                }
            }
        }
    }
    renewals
}

fn dl_active(test: &mut ComponentTest, ts: u8) -> bool {
    test.router
        .get_entity(TetraEntity::Umac)
        .unwrap()
        .as_any_mut()
        .downcast_mut::<UmacBs>()
        .unwrap()
        .channel_scheduler
        .circuit_is_active(tetra_core::Direction::Dl, ts)
}

#[test]
fn active_network_voice_survives_original_six_minute_expiry() {
    let mut test = setup();
    let (_, ts) = start(&mut test, uuid::Uuid::new_v4(), 2501767);
    let renewals = feed_voice(&mut test, ts, 8 * 60 * 18);
    assert!(
        dl_active(&mut test, ts),
        "active voice circuit was closed because of its creation age"
    );
    assert!(renewals >= 3, "radio T310 was not periodically renewed during the long call");
}

#[test]
fn uplink_voice_keeps_a_bidirectional_circuit_alive() {
    let mut test = setup();
    let (_, ts) = start(&mut test, uuid::Uuid::new_v4(), 2501767);
    for _ in 0..8 * 60 * 18 {
        test.submit_message(SapMsg {
            sap: Sap::TmdSap,
            src: TetraEntity::Lmac,
            dest: TetraEntity::Umac,
            msg: SapMsgInner::TmdCircuitDataInd(TmdCircuitDataInd { ts, data: vec![0; 274] }),
        });
        test.run_stack(Some(4));
        test.dump_sinks();
    }
    assert!(dl_active(&mut test, ts), "accepted uplink voice did not renew its circuit");
}

#[test]
fn repeated_speaker_changes_reuse_a_busy_circuit_past_its_original_expiry() {
    let mut test = setup();
    let mut uuid = uuid::Uuid::new_v4();
    let (call_id, ts) = start(&mut test, uuid, 2501767);
    for speaker in 0..5 {
        feed_voice(&mut test, ts, 1600);
        assert!(dl_active(&mut test, ts), "speaker {} lost the shared circuit", speaker);
        control(&mut test, CallControl::NetworkCallEnd { brew_uuid: uuid });
        test.run_stack(Some(72));
        test.dump_sinks();
        uuid = uuid::Uuid::new_v4();
        assert_eq!(start(&mut test, uuid, 2501768 + speaker), (call_id, ts));
    }
}

#[test]
fn missing_network_end_still_releases_silent_call_and_frees_slot() {
    let mut test = setup();
    let uuid = uuid::Uuid::new_v4();
    let (_, ts) = start(&mut test, uuid, 2501767);
    feed_voice(&mut test, ts, 20);
    // Existing ~3s no-voice detection plus ~5s hangtime must still work.
    test.run_stack(Some(1200));
    assert!(!dl_active(&mut test, ts));
    assert!(test.config.state_read().timeslot_alloc.is_free(ts));
    assert!(test.dump_sinks().iter().any(|msg| matches!(msg.msg,
        SapMsgInner::CmceCallControl(CallControl::NetworkCallEnd { brew_uuid }) if brew_uuid == uuid)));
    assert_eq!(start(&mut test, uuid::Uuid::new_v4(), 2501768).1, ts);
}

#[test]
fn circuit_watchdog_notifies_brew_even_without_umac_timeout() {
    let mut test = setup_components(false);
    let uuid = uuid::Uuid::new_v4();
    let (_, ts) = start(&mut test, uuid, 2501767);
    // Simulate a lost UMAC inactivity notification; the safety watchdog is still needed.
    test.run_stack(Some(6 * 60 * 18 * 4 + 32));
    let msgs = test.dump_sinks();
    assert!(test.config.state_read().timeslot_alloc.is_free(ts));
    assert_eq!(
        msgs.iter()
            .filter(|msg| matches!(msg.msg,
        SapMsgInner::CmceCallControl(CallControl::NetworkCallEnd { brew_uuid }) if brew_uuid == uuid))
            .count(),
        1
    );
    test.run_stack(Some(100));
    assert!(test.dump_sinks().is_empty(), "closed circuit kept generating lifecycle messages");
}

#[test]
fn radio_timer_renewal_reaches_a_valid_traffic_half_slot() {
    let mut test = setup();
    // Replace the MLE sink with the actual MLE/LLC path to exercise FACCH framing.
    test.register_entity(MleBs::new(test.config.clone()));
    test.register_entity(Llc::new(test.config.clone()));
    let (_, ts) = start(&mut test, uuid::Uuid::new_v4(), 2501767);
    let mut stolen = 0;
    for _ in 0..3 * 60 * 18 {
        test.submit_message(SapMsg {
            sap: Sap::TmdSap,
            src: TetraEntity::Brew,
            dest: TetraEntity::Umac,
            msg: SapMsgInner::TmdCircuitDataReq(TmdCircuitDataReq { ts, data: vec![0; 35] }),
        });
        test.run_stack(Some(4));
        for msg in test.dump_sinks() {
            if let SapMsgInner::TmvUnitdataReq(slot) = msg.msg {
                for block in slot.blk1.into_iter().chain(slot.blk2) {
                    if block.logical_channel == LogicalChannel::Stch {
                        assert!(block.mac_block.get_len() <= 124);
                        stolen += 1;
                    }
                }
            }
        }
    }
    assert!(stolen > 0, "D-INFO renewal never reached the traffic channel");
    assert!(dl_active(&mut test, ts));
}
