def _get_app_route():
	"""Return the Desk route format matching the running Frappe major version."""
	try:
		import frappe

		major = str(getattr(frappe, "__version__", "") or "").split(".", 1)[0].strip()
		if major.isdigit() and int(major) <= 15:
			return "/app/app-installer"
	except Exception:
		pass
	return "/desk/app-installer"


app_name = "app_installer"
app_title = "App Installer"
app_publisher = "Jeeshan Aakila"
app_description = "Install standalone Frappe apps from GitHub directly inside ERPNext Desk"
app_email = "jishanaakila11@gmail.com"
app_license = "mit"

required_apps = ["frappe"]

add_to_apps_screen = [
	{
		"name": "app_installer",
		"logo": "/assets/frappe/images/frappe-framework-logo.svg",
		"title": "App Installer",
		"route": _get_app_route(),
		"has_permission": "app_installer.permissions.has_app_permission",
	}
]

scheduler_events = {
	"hourly": [
		"app_installer.app_installer.doctype.app_installer.app_installer.scheduled_check_updates",
	]
}
