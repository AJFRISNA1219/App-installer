# App Installer

Lightweight Frappe / ERPNext v16 custom app for installing standalone Frappe apps from GitHub directly inside ERPNext Desk (System Manager only).

## Installation

```bash
cd ~/frappe-bench
bench get-app <repo-url>
bench --site <your-site> install-app app_installer
bench --site <your-site> migrate
bench build --app app_installer
bench --site <your-site> clear-cache
bench restart
```
