"""The Home Assistant client: one connection, and three narrow facades over it.

`transport` moves frames; `commands` is the ONLY module that contains Home Assistant command
strings and turns typed requests into frames and replies back into domain values; `link` owns
authentication (standalone or supervisor), reply correlation, reconnection and resubscription and
implements the `HaLink` port. `voice_ha`, `operator_ha` and `witness_ha` implement the role ports
and are where enforcement sits at its lowest: `VoiceHa` re-checks the NEVER list and the audited
scripts and scenes itself, and is the only code that can construct an actuating request. No other
package imports this one except the composition root.
"""
