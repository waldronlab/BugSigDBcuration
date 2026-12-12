# BugSigDBcuration
For documenting issues related to BugSigDB curation.

Outreachy applicants see https://github.com/waldronlab/BugSigDBcuration/issues/94 for more information

# bugsigdb-related links

* [bugsigdb.org](https://bugsigdb.org): A Comprehensive Database of Published Microbial Signatures
* [BugSigDB issue tracker](https://github.com/waldronlab/BugSigDB/issues): Report bugs or feature requests for bugsigdb.org
* [BugSigDBExports](https://github.com/waldronlab/BugSigDBExports): Hourly data exports of bugsigdb.org
* [Stable data releases](https://zenodo.org/records/6468009): Periodic manually-reviewed stable data releses on Zenodo
* [bugsigdbr](https://bioconductor.org/packages/bugsigdbr/): R/Bioconductor access to published microbial signatures from BugSigDB
* [Curation issues](https://github.com/waldronlab/BugSigDBcuration/issues): Report curation issues, requests studies to be added
* [bugSigSimple](https://github.com/waldronlab/bugSigSimple): Simple analyses of BugSigDB data in R
* [BugSigDBStats](https://github.com/waldronlab/BugSigDBStats): Statistics and trends of BugSigDB
* [BugSigDBPaper](https://github.com/waldronlab/BugSigDBPaper): Reproduces analyses of the [Nature Biotechnology publication](https://www.nature.com/articles/s41587-023-01872-y)
* Join the [#bugsigdb channel](https://community-bioc.zulipchat.com/#narrow/channel/507638-bugsigdb) of the [community-bioc Zulip team](https://community-bioc.zulipchat.com/)

# Automated triage rules

New `paper to curate` issues get an automated triage comment (see [#2220](https://github.com/waldronlab/BugSigDBcuration/issues/2220)). Anyone with write access can add mechanical follow-up actions in [`triage-rules.yml`](triage-rules.yml), such as labelling issues by disease group, or commenting on and closing issues for journals we are not curating. Rules are decided from what the triage comment already says, so they never call the LLM again. A rule can also skip the LLM for new issues by journal or DOI prefix.

The triage applies the rules to each issue it triages. When `triage-rules.yml` changes on `main`, the **Apply triage rules** workflow also applies them to open issues that already have a triage comment, except rules marked `existing_issues: false`. To preview first, run that workflow by hand: it is a dry run by default. Each rule acts on an issue only once, so removing a label a rule added, or reopening an issue it closed, sticks.
