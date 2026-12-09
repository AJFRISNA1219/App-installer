function derive_app_name_from_url(repo_link) {
	const raw = (repo_link || "").trim().replace(/\/+$/, "");
	if (!raw || !raw.includes("/")) {
		return "";
	}
	let repo = raw.split("/").pop() || "";
	if (repo.endsWith(".git")) {
		repo = repo.slice(0, -4);
	}
	const normalized = repo.toLowerCase().replace(/[^a-z0-9_]+/g, "_").replace(/^_+|_+$/g, "");
	return /^[a-z]/.test(normalized) ? normalized : "";
}

function open_add_new_app_dialog(listview) {
	const d = new frappe.ui.Dialog({
		title: __("Add New App"),
		fields: [
			{
				fieldname: "repo_link",
				fieldtype: "Data",
				label: __("GitHub Repository Link"),
				reqd: 1,
				placeholder: "https://github.com/owner/repo.git",
				onchange() {
					const current_name = (d.get_value("app_name") || "").trim();
					if (!current_name) {
						const suggested = derive_app_name_from_url(d.get_value("repo_link"));
						if (suggested) {
							d.set_value("app_name", suggested);
						}
					}
				},
			},
			{
				fieldname: "app_name",
				fieldtype: "Data",
				label: __("App Name"),
				description: __("Auto-filled from GitHub URL if left blank (lowercase letters, digits, underscores)"),
			},
			{
				fieldname: "branch",
				fieldtype: "Data",
				label: __("Branch"),
				default: "main",
				reqd: 1,
			},
			{
				fieldname: "grant_roles",
				fieldtype: "Small Text",
				label: __("Grant Access to Roles"),
				default: "System Manager",
				description: __("Comma-separated roles to grant Desk & module access after install"),
			},
			{
				fieldname: "install_now",
				fieldtype: "Check",
				label: __("Install Immediately"),
				default: 1,
			},
		],
		primary_action_label: __("Add & Install"),
		primary_action(values) {
			frappe.call({
				method: "app_installer.app_installer.doctype.app_installer.app_installer.add_new_app",
				args: values,
				freeze: true,
				freeze_message: __("Adding app..."),
				callback(r) {
					d.hide();
					const res = r.message || {};
					frappe.show_alert({
						message: __("App {0} ({1}).", [res.name || values.app_name, res.status || "Added"]),
						indicator: res.status === "Installing" ? "orange" : "green",
					});
					if (listview) {
						listview.refresh();
					}
				},
			});
		},
	});
	d.show();
}

function queue_row_action(doc, method, freeze_message, alert_template) {
	frappe.call({
		method: method,
		args: { name: doc.name },
		freeze: true,
		freeze_message: freeze_message,
		callback() {
			frappe.show_alert({
				message: __(alert_template, [doc.app_name || doc.name]),
				indicator: "orange",
			});
			if (cur_list) {
				cur_list.refresh();
			}
		},
	});
}

frappe.listview_settings["App Installer"] = {
	add_fields: ["status", "installed_version", "available_version", "update_status", "commits_behind"],

	onload(listview) {
		listview.page.add_inner_button(__("Add New App"), () => open_add_new_app_dialog(listview));
		listview.page.add_inner_button(__("Check Updates"), () => {
			frappe.call({
				method: "app_installer.app_installer.doctype.app_installer.app_installer.check_updates",
				freeze: true,
				freeze_message: __("Checking updates for installed apps..."),
				callback(r) {
					var res = r.message || {};
					var updates = (res.updates_available || []).length;
					var checked = (res.checked || []).length;
					frappe.show_alert({
						message: __("Checked {0} app(s): {1} update(s) available.", [checked, updates]),
						indicator: updates ? "blue" : "green",
					});
					listview.refresh();
				},
			});
		});
		listview.page.add_inner_button(__("Sync Installed Apps"), () => {
			frappe.call({
				method: "app_installer.app_installer.doctype.app_installer.app_installer.sync_installed_apps",
				freeze: true,
				freeze_message: __("Syncing installed apps..."),
				callback(r) {
					var res = r.message || {};
					frappe.show_alert({
						message: __("Synced apps: {0} created, {1} updated.", [
							(res.created || []).length,
							(res.updated || []).length,
						]),
						indicator: "green",
					});
					listview.refresh();
				},
			});
		});
	},

	get_indicator(doc) {
		if (doc.status === "Installing") {
			return [__("Installing"), "orange", "status,=,Installing"];
		}
		if (doc.status === "Uninstalling") {
			return [__("Uninstalling"), "orange", "status,=,Uninstalling"];
		}
		if (doc.status === "Installed" && doc.update_status === "Updating") {
			return [__("Updating"), "orange", "update_status,=,Updating"];
		}
		if (doc.status === "Installed" && doc.update_status === "Update Available") {
			return [__("Update Available"), "blue", "update_status,=,Update Available"];
		}
		var color_map = {
			"Not Installed": "gray",
			Installed: "green",
			Failed: "red",
		};
		var status = doc.status || "Not Installed";
		return [__(status), color_map[status] || "gray", `status,=,${status}`];
	},

	button: {
		show(doc) {
			return (
				doc.status !== "Installing" &&
				doc.status !== "Uninstalling" &&
				doc.update_status !== "Updating"
			);
		},
		get_label(doc) {
			if (doc && doc.status === "Installed" && doc.update_status === "Update Available") {
				return __("Update");
			}
			return __("Install");
		},
		get_description(doc) {
			if (doc && doc.status === "Installed" && doc.update_status === "Update Available") {
				return __("Update {0}", [doc.app_name || doc.name]);
			}
			return __("Install {0}", [doc.app_name || doc.name]);
		},
		action(doc) {
			if (doc.status === "Installed" && doc.update_status === "Update Available") {
				queue_row_action(
					doc,
					"app_installer.app_installer.doctype.app_installer.app_installer.enqueue_update",
					__("Queueing app update..."),
					"Update queued for {0}."
				);
				return;
			}
			queue_row_action(
				doc,
				"app_installer.app_installer.doctype.app_installer.app_installer.enqueue_install",
				__("Queueing app installation..."),
				"Installation queued for {0}."
			);
		},
	},
};
