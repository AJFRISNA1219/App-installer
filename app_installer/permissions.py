import frappe


def has_app_permission() -> bool:
	"""Allow App Installer access only for System Manager users."""
	return "System Manager" in (frappe.get_roles() or [])
