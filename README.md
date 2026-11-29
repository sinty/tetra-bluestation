```
░▀█▀░█▀▀░▀█▀░█▀▄░█▀█░░░░░█▀▄░█░░░█░█░█▀▀░█▀▀░▀█▀░█▀█░▀█▀░▀█▀░█▀█░█▀█
░░█░░█▀▀░░█░░█▀▄░█▀█░▄▄▄░█▀▄░█░░░█░█░█▀▀░▀▀█░░█░░█▀█░░█░░░█░░█░█░█░█
░░▀░░▀▀▀░░▀░░▀░▀░▀░▀░░░░░▀▀░░▀▀▀░▀▀▀░▀▀▀░▀▀▀░░▀░░▀░▀░░▀░░▀▀▀░▀▀▀░▀░▀
```

This is a FOSS TETRA stack aimed at providing an extensible basis for TETRA experimentation and research. At this point, it's alpha code. The stack serves a downlink base station signal, and a properly configured MS is able to receive the emitted downlink signal, connect to it, and attach to talkgroups. Voice calls are partially supported. Connectivity through Brew with the larger BrandMeister network is also optionally available. Lots of other functionality is currently not implemented, although parsing code for most TETRA protocol messages is already present. 

## Documentation

Project documentation for tetra-bluestation is maintained in a separate repository, as a wiki.

https://github.com/MidnightBlueLabs/tetra-bluestation-docs/wiki

The documentation repository contains:
- Hardware and SDR considerations 
- Configuration file reference and examples  
- Build and runtime instructions   
- Practical notes 

Contributions to the documentation follow the same pull-request-based workflow as the main codebase, see the appropriate "Contributions" chapter.

### Dashboard and local research notes

The following project notes are in Russian:

- [tetra-dash](contrib/tetra-dash/README.md): live dashboard, SDS and Home Mode
  Display, waiting for radio-channel release, deployment and rollback on Windows
  and macOS. Confirmed messaging results are in
  [the diagnostic evidence](contrib/tetra-dash/evidence/message-diagnosis-20261129.json).
- [Radio display research](contrib/radio-display-lab/README.md): confirmed packet
  formats, RF decoding, firmware audits, and the limits of SS-TPI and remote
  display commands. Firmware binaries and raw IQ captures are not included.
- [DGNA research](contrib/dgna-lab/README.md) and
  [FACCH results](contrib/dgna-lab/FACCH.md): isolated trials, acknowledgements,
  affiliation fixes, cleanup, and the return to ordinary operation.
- [Project knowledge](AGENTS.md): current operational facts and historical
  observations. Historical lab states do not authorize new experiments.

Research directories retain their historical checkpoint manifests. Their
`publication-sha256.json` files describe the published snapshot; publication
metadata identifies reports with private endpoint addresses removed. The
unredacted local originals and transient deployment reports remain outside Git.
The [archived worktree patch](contrib/radio-display-lab/worktree-research-candidate.patch)
preserves separate Rust research changes without applying them to this revision.

## Acknowledgements

- Thanks to Harald Welte and the osmocom crew for their amazing initial work on osmocom-tetra, without which this project would not have existed. 
- Many thanks to Tatu Peltola, who graciously augmented rust-soapysdr with the required timestamping functionality to facilitate robust rx/tx, and also provided a rust-native Viterbi encoder/decoder class used in the LMAC.
- Many thanks to the awesome contributers helping to make BlueStation as stable, fancy and feature-rich as can be. 
- Thanks to Stichting NLnet, who agreed on allocating a part of the [RETETRA3 project](https://nlnet.nl/project/RETETRA3/) grant to the implementation of FOSS software for TETRA. 
