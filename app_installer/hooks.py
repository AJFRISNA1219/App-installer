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
		"route": "/desk/app-installer",
		"has_permission": "app_installer.permissions.has_app_permission",
	}
]
