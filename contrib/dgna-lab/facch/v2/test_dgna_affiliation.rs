#![allow(unused_imports)]
mod common;

use tetra_config::bluestation::StackMode;
use tetra_core::tetra_entities::TetraEntity;
use tetra_core::{BitBuffer, Sap, SsiType, TdmaTime, TetraAddress, TxState, debug};
use tetra_pdus::cmce::enums::party_type_identifier::PartyTypeIdentifier;
use tetra_pdus::cmce::fields::basic_service_information::BasicServiceInformation;
use tetra_pdus::cmce::pdus::u_setup::USetup;
use tetra_saps::control::brew::{BrewSubscriberAction, MmSubscriberUpdate};
use tetra_saps::control::enums::circuit_mode_type::CircuitModeType;
use tetra_saps::control::enums::communication_type::CommunicationType;
use tetra_saps::lcmc::LcmcMleUnitdataInd;
use tetra_saps::sapmsg::{SapMsg, SapMsgInner};

use crate::common::ComponentTest;

const TEST_GSSI: u32 = 909001;
const TEST_ISSI: u32 = 2501206;

/// Helper: register a subscriber on a GSSI so CMCE accepts calls for that group.
fn register_subscriber(test: &mut ComponentTest, issi: u32, gssi: u32) {
    let register = SapMsg {
        sap: Sap::Control,
        src: TetraEntity::Mm,
        dest: TetraEntity::Cmce,
        msg: SapMsgInner::MmSubscriberUpdate(MmSubscriberUpdate {
            issi,
            groups: vec![],
            action: BrewSubscriberAction::Register,
        }),
    };
    test.submit_message(register);
    test.run_stack(Some(1));

    let affiliate = SapMsg {
        sap: Sap::Control,
        src: TetraEntity::Mm,
        dest: TetraEntity::Cmce,
        msg: SapMsgInner::MmSubscriberUpdate(MmSubscriberUpdate {
            issi,
            groups: vec![gssi],
            action: BrewSubscriberAction::Affiliate,
        }),
    };
    test.submit_message(affiliate);
    test.run_stack(Some(1));
    test.dump_sinks();
}

/// Helper: build a U-SETUP SAP message for a group call.
fn build_u_setup_msg(calling_issi: u32, dest_gssi: u32) -> SapMsg {
    let u_setup = USetup {
        area_selection: 0,
        hook_method_selection: false,
        simplex_duplex_selection: false,
        basic_service_information: BasicServiceInformation {
            circuit_mode_type: CircuitModeType::TchS,
            encryption_flag: false,
            communication_type: CommunicationType::P2Mp,
            slots_per_frame: None,
            speech_service: Some(0),
        },
        request_to_transmit_send_data: false,
        call_priority: 0,
        clir_control: 0,
        called_party_type_identifier: PartyTypeIdentifier::Ssi,
        called_party_ssi: Some(dest_gssi as u64),
        called_party_short_number_address: None,
        called_party_extension: None,
        external_subscriber_number: None,
        facility: None,
        dm_ms_address: None,
        proprietary: None,
    };

    let mut sdu = BitBuffer::new_autoexpand(80);
    u_setup.to_bitbuf(&mut sdu).expect("Failed to serialize USetup");
    sdu.seek(0);

    SapMsg {
        sap: Sap::LcmcSap,
        src: TetraEntity::Mle,
        dest: TetraEntity::Cmce,
        msg: SapMsgInner::LcmcMleUnitdataInd(LcmcMleUnitdataInd {
            sdu,
            handle: 1,
            endpoint_id: 1,
            link_id: 1,
            received_tetra_address: TetraAddress::new(calling_issi, SsiType::Issi),
            chan_change_resp_req: false,
            chan_change_handle: None,
        }),
    }
}


use tetra_entities::cmce::cmce_bs::CmceBs;
use tetra_entities::cmce::subentities::cc_bs::{CcBsSubentity,build_lab_tpi_dinfo};
use tetra_entities::net_control::{make_control_link,ControlCommand,ControlResponse};
use tetra_entities::llc::components::fcs::compute_fcs;
use tetra_pdus::cmce::pdus::{d_setup::DSetup,d_info::DInfo};
use tetra_pdus::cmce::fields::ss_tpi::build_tpi_inform_facility;
use tetra_saps::tma::TmaUnitdataInd;

fn llc_input(raw: BitBuffer)->SapMsg {
 SapMsg {sap:Sap::TmaSap,src:TetraEntity::Umac,dest:TetraEntity::Llc,
  msg:SapMsgInner::TmaUnitdataInd(TmaUnitdataInd {pdu:Some(raw),
   main_address:TetraAddress::new(2503492,SsiType::Issi),scrambling_code:0,endpoint_id:0,
   new_endpoint_id:None,css_endpoint_id:None,air_interface_encryption:0,
   chan_change_response_req:false,chan_change_handle:None,chan_info:None})}
}
fn run_llc(raw:BitBuffer)->Vec<SapMsg> {
 let mut t=ComponentTest::new(StackMode::Bs,None);
 t.populate_entities(vec![TetraEntity::Llc],vec![TetraEntity::Mle,TetraEntity::Umac]);
 t.submit_message(llc_input(raw));t.run_stack(Some(8));t.dump_sinks()
}
fn ack_with_fcs(bad:bool)->BitBuffer {
 let payload="01010000000001000001011010101100100000001000011011101111011001001001100";
 let mut b=BitBuffer::from_bitstr(&format!("01111{}",payload));
 b.seek(b.get_len());
 let mut crc=compute_fcs(&b,5,b.get_len());
 if bad {crc^=1;}
 // from_bitstr is fixed capacity, make an expandable copy before appending.
 let mut full=BitBuffer::new_autoexpand(20);b.seek(0);
 let n=b.get_len();full.copy_bits(&mut b,n);full.write_bits(crc as u64,32);full.seek(0);full
}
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
    assert_eq!(p.main_address.ssi,2503492);assert_eq!(p.main_address.ssi_type,SsiType::Issi);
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
