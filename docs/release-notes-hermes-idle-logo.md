# Hermes Operations: the Hermes logo girl on the idle screen

When Hermes is idle, the display now always shows the standard Hermes logo girl,
even if a specific Hermes role theme is selected or a different role was active
a moment earlier. This also applies while the reset countdown is on screen, and
the idle label reads Hermes to match the artwork. Active-agent behavior is
unchanged: every agent still gets its own distinct sprite while working or
waiting, and permission, error and the brief completion window behave as before.
The countdown and text layout, non-Hermes themes, device settings, and
transitions or reconnects are unchanged, and a stale previous role or cached
frame can no longer repaint role artwork after the display goes idle.

Tests: seven targeted regressions were added (all eight Hermes themes at both
panel sizes, role switch to idle and on to a different role, the reset countdown,
stale last-agent and cache paths, reconnect and reconfigure, and the static idle
screen) and the full 221-test suite passes.

Deployment and merge await owner approval.
