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

frappe.listview_settings["App Installer"] = {
	add_fields: ["status"],

	onload(listview) {
		listview.page.add_inner_button(__("Add New App"), () => open_add_new_app_dialog(listview));
	},

	get_indicator(doc) {
		const color_map = {
			"Not Installed": "gray",
			Installing: "orange",
			Installed: "green",
			Failed: "red",
		};
		const status = doc.status || "Not Installed";
		return [__(status), color_map[status] || "gray", `status,=,${status}`];
	},

	button: {
		show(doc) {
			return doc.status !== "Installing";
		},
		get_label() {
			return __("Install");
		},
		get_description(doc) {
			return __("Install {0}", [doc.app_name || doc.name]);
		},
		action(doc) {
			frappe.call({
				method: "app_installer.app_installer.doctype.app_installer.app_installer.enqueue_install",
				args: { name: doc.name },
				freeze: true,
				freeze_message: __("Queueing app installation..."),
				callback() {
					frappe.show_alert({
						message: __("Installation queued for {0}.", [doc.app_name || doc.name]),
						indicator: "orange",
					});
					if (cur_list) {
						cur_list.refresh();
					}
				},
			});
		},
	},
};
