frappe.listview_settings["App Installer"] = {
	add_fields: ["status"],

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
					cur_list?.refresh();
				},
			});
		},
	},
};
