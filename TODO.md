# ArcTree and ArcRePack follow-up work

## Local checks

- [ ] Test recovery after a real Windows VM reboot, including a child process that outlives the test runner. Verify that active work stays protected and logs survive.
- [ ] Test cleanup of long paths and locked files on Windows. Confirm that a later retry preserves both old and new diagnostics.
- [ ] Add an optional machine-readable cleanup report for scheduled checks. Include paths, actions, skip reasons and log counts. Exclude log contents and command arguments.

## Performance and releases

- [ ] Turn the previous 5,000-file and 50,000-file benchmarks into a repeatable comparison. Keep the two tree passes and test both directions of incremental state exchange. Write reports to `ARCTREE_PROFILE_DIR`.
- [ ] Review TestPyPI index wait times across several releases before adjusting the polling interval or timeout.
- [ ] Evaluate code signing for the Windows launchers and measure false positives in an isolated Windows environment.
