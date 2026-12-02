"""Confirmation gate for physical or destructive telescope actions."""

PHYSICAL_ACTIONS: frozenset[str] = frozenset(
    {
        "scope_park",
        "scope_move_to_horizon",
        "reboot",
        "shutdown",
        # Real device RPC method names. A schedule item can forward an arbitrary
        # action straight to the firmware (add_schedule_item does not whitelist
        # actions, and the scheduler's else-branch sends {"method": action}), so
        # the pi_* reboot/shutdown methods must be gated as schedule items too --
        # the bare "reboot"/"shutdown" labels above only match the direct tools.
        "pi_reboot",
        "pi_shutdown",
    }
)


def gate(action: str, confirm: bool) -> dict | None:
    """Return a refusal dict if a physical action lacks confirmation, else None."""
    if action in PHYSICAL_ACTIONS and not confirm:
        return {
            "ok": False,
            "error": f"{action} requires confirm=true",
            "requires_confirmation": True,
        }
    return None
