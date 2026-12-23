# Hermes Operations: a distinct sprite for every Hermes agent

## Reported bug

On the Hermes Operations theme, the same green skull appeared while different
Hermes agents were active. Analyst and researcher were reported examples, not
the full scope.

## Root cause

Two defects, confirmed by reproduction rather than assumed:

1. **Primary: fixed-artwork Hermes themes ignored the active agent.** When a
   specific role's artwork was selected (for example the analyst theme), every
   agent kept showing that theme's sprite while the text lane correctly showed
   the real agent name.
2. **Secondary: the role sprites were not distinct enough at panel scale.**
   Analyst and bills shared a near-identical silhouette (overlap around 0.97
   both at 32x32 and at the 16x16 crop the wide panel shows), reading as one
   sprite in two colors.

Contributing issues made the symptom worse: idle collapsed every role to the
default Hermes artwork, alternate spellings of a profile name (case,
whitespace, a `hermes-` prefix, a trailing `~`, `default`/`main`) fell back to
the default, and a missing asset raised an error instead of degrading.

## Configured roles

Eight roles: default (Hermes), orchestrator, engineer, reviewer, researcher,
analyst, writer and bills. Each has its own six-state sprite pack.

## Changes

- **Mapping and normalization.** One helper now canonicalizes profile names and
  is shared by the state reader, the daemon and the renderer. A configured
  active Hermes agent determines the artwork regardless of which Hermes theme
  is selected, so switching agents can never leave the previous agent's
  picture on screen.
- **Sprite assets.** Analyst and bills were redesigned (analyst: splayed prongs
  under a narrow waist; bills: dome head, narrow neck, stub torso) and
  regenerated from the generator script, which reproduces the committed files.
  No other role design changed.
- **Cache.** The render key now includes the role and a renderer version, so a
  different agent can never reuse a previous agent's cached frame.
- **Fallbacks.** Idle returns to the selected theme's role artwork; unknown
  agents use the default Hermes sprite; non-Hermes backends keep the theme
  fallback; missing artwork warns and degrades instead of raising. A fixed
  artwork choice keeps that role's art.
- **Reconnect.** A dropped link discards the cached snapshot, render and stream
  frames, so reconnecting shows the agent that is active now.

## Visual verification

After the art pass, the worst-case silhouette overlap between any two roles is
0.781 Dice at 32x32 and 0.753 Dice at the wide panel's 16x16 crop; before the
change the worst pair (analyst vs bills) was 0.961 and 0.967. The independent
review separately measured the worst pair at 0.600 IoU (32x32) and 0.603 IoU
(64x16), with analyst vs bills down to 0.30, using deterministic render fixtures
and zoomed images of every role. All 48 role GIFs have unique content hashes
and all eight packs validate.

## Tests

- `tests/test_hermes.py`: **30 tests pass** (6 existed on main; 24 were added
  with the fix and the regression coverage).
- Full suite: **215 tests pass**.
- The new tests cover the full role-to-sprite mapping and uniqueness, alias
  and case normalization, agent transitions, concurrent-agent rotation and
  waiting priority, render cache determinism and invalidation, reconnect and
  reconfigure, idle/unknown/error/other-backend fallbacks, and unchanged
  non-Hermes themes at both panel sizes. They fail against the pre-fix
  sources, confirming they catch the original defects.

## Other themes and devices

The review found classic, bars, radar, terminal, hal and jelly renders
bit-identical to main at both 32x32 and 64x16 panel sizes, and a regression
test asserts that no non-Hermes theme or device uses Hermes role art.

## Independent review

Approved at the reviewed head, with deterministic render fixtures and zoomed
visual evidence for every role, plus a live run checking transitions,
idle/unknown/error fallbacks, alias normalization, reconnect and quota
refresh.

One non-blocking note: a single missing status inside an otherwise valid pack
still falls back silently without a warning.

## Release readiness

Ready to release as a reviewed, local-only change. No deployment or restart of
running displays was performed as part of this work, and local settings and
active displays were preserved.

---

**Library note (short):** PixelPet Hermes Operations: each Hermes agent now
shows its own distinct sprite, including under fixed Hermes artwork themes,
with role-aware caching, normalized profile names and safe fallbacks. Other
themes and devices are unchanged; 215 tests pass.
