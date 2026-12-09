from __future__ import annotations

import frappe


def has_app_permission() -> bool:
	"""Allow App Installer access for Administrators, System Managers, or authorized roles."""
	roles = frappe.get_roles() or []
	if "Administrator" in roles or "System Manager" in roles:
		return True
	has_perm = getattr(frappe, "has_permission", None)
	if callable(has_perm):
		try:
			return bool(has_perm("App Installer", "read"))
		except Exception:
			return False
	return False
