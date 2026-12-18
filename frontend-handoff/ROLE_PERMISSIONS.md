# EventSync Role Permissions Matrix

A single user account (`users`) may hold one or more active roles in `user_roles`. Holding a role never bypasses object-level ownership or session assignments.

| Capability | Public (Unauth) | Participant | Volunteer Checker | Event Organizer |
| :--- | :---: | :---: | :---: | :---: |
| Browse published events & sessions | Yes | Yes | Yes | Yes |
| Register / cancel / refresh own token | No | Yes | Only if also `participant` | Only if also `participant` |
| View own attendance history | No | Yes | Only if also `participant` | Only if also `participant` |
| Accept volunteer invitation | Token-gated | Token-gated | N/A | N/A |
| View assigned sessions & eligible participants | No | No | Assigned sessions only | All managed sessions |
| Execute normal participant check-in (token scan) | No | No | Assigned sessions only (cannot self-check-in) | **No** (organizers use direct corrections) |
| Submit attendance correction request (`pending`) | No | No | Assigned sessions only | Use direct correction instead |
| Approve / reject correction requests | No | No | No | Owned events only (`requested_by != self`) |
| Execute direct attendance correction | No | No | No | Owned events only (reason required) |
| Create / update events & sessions & capacity | No | No | No | Owned events only |
| Invite / revoke volunteers & session assignments | No | No | No | Owned events only |
| View audit logs & live event stats | No | No | No | Yes (managed events) |
| Deactivate user / revoke role | No | No | No | Yes (cannot self-deactivate) |
| Subscribe to Participant SSE | No | Own data only | Only if also `participant` | Only if also `participant` |
| Subscribe to Volunteer Session SSE | No | No | Assigned sessions only | No |
| Subscribe to Organizer Event SSE | No | No | No | Owned events only |
