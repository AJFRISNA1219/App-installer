function derive_app_name_from_repo(repo_link) {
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

function stop_install_polling(frm) {
	if (frm._install_poll_timer) {
		clearInterval(frm._install_poll_timer);
		frm._install_poll_timer = null;
	}
}

function start_install_polling(frm) {
	stop_install_polling(frm);
	if (frm.is_new() || frm.doc.status !== "Installing") {
		return;
	}

	frm._install_poll_timer = setInterval(() => {
		if (cur_frm !== frm || frm.doc.status !== "Installing") {
			stop_install_polling(frm);
			return;
		}
		frm.reload_doc();
	}, 4000);
}

function run_enqueue_install(frm, force_retry = 0) {
	const proceed = () => {
		frappe.call({
			method: "app_installer.app_installer.doctype.app_installer.app_installer.enqueue_install",
			args: { name: frm.doc.name, force_retry: force_retry ? 1 : 0 },
			freeze: true,
			freeze_message: __("Queueing app installation..."),
			callback() {
				frappe.show_alert({
					message: __("Installation queued for {0}.", [frm.doc.app_name || frm.doc.name]),
					indicator: "orange",
				});
				frm.reload_doc();
			},
		});
	};

	if (frm.is_new() || frm.is_dirty()) {
		frm.save().then(() => proceed());
	} else {
		proceed();
	}
}

function run_grant_access(frm) {
	const proceed = () => {
		frappe.call({
			method: "app_installer.app_installer.doctype.app_installer.app_installer.grant_app_access",
			args: { name: frm.doc.name, roles: frm.doc.grant_roles || "System Manager" },
			freeze: true,
			freeze_message: __("Configuring app access..."),
			callback(r) {
				const res = r.message || {};
				frappe.show_alert({
					message: __("Access updated for {0} ({1}).", [
						frm.doc.app_name || frm.doc.name,
						(res.roles || []).join(", ") || __("Default"),
					]),
					indicator: "green",
				});
				frm.reload_doc();
			},
		});
	};

	if (frm.is_new() || frm.is_dirty()) {
		frm.save().then(() => proceed());
	} else {
		proceed();
	}
}

frappe.ui.form.on("App Installer", {
	setup(frm) {
		$(frm.wrapper).on("remove", () => stop_install_polling(frm));
	},

	repo_link(frm) {
		if (frm.is_new() && !frm.doc.app_name && frm.doc.repo_link) {
			const suggested = derive_app_name_from_repo(frm.doc.repo_link);
			if (suggested) {
				frm.set_value("app_name", suggested);
			}
		}
	},

	refresh(frm) {
		stop_install_polling(frm);

		if (!frm.is_new() && frm.doc.status !== "Installing") {
			frm.page.set_primary_action(__("Install"), () => run_enqueue_install(frm, 0));
			if (frm.doc.status === "Installed") {
				frm.add_custom_button(__("Add Access"), () => run_grant_access(frm));
			}
		} else if (frm.doc.status === "Installing") {
			frm.page.clear_primary_action();
			frm.add_custom_button(__("Retry Install"), () => run_enqueue_install(frm, 1));
			start_install_polling(frm);
		}
	},

	install_btn(frm) {
		if (frm.doc.status === "Installing") {
			frappe.confirm(
				__("Installation is marked as Installing. Retry installation now?"),
				() => run_enqueue_install(frm, 1)
			);
			return;
		}
		run_enqueue_install(frm, 0);
	},

	grant_access_btn(frm) {
		run_grant_access(frm);
	},
});
