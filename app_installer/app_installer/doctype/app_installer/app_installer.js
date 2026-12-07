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

function run_enqueue_install(frm) {
	const proceed = () => {
		frappe.call({
			method: "app_installer.app_installer.doctype.app_installer.app_installer.enqueue_install",
			args: { name: frm.doc.name },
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

frappe.ui.form.on("App Installer", {
	setup(frm) {
		$(frm.wrapper).on("remove", () => stop_install_polling(frm));
	},

	refresh(frm) {
		stop_install_polling(frm);

		if (!frm.is_new() && frm.doc.status !== "Installing") {
			frm.page.set_primary_action(__("Install"), () => run_enqueue_install(frm));
		} else if (frm.doc.status === "Installing") {
			frm.page.clear_primary_action();
			start_install_polling(frm);
		}
	},

	install_btn(frm) {
		if (frm.doc.status === "Installing") {
			frappe.msgprint(__("Installation is already in progress."));
			return;
		}
		run_enqueue_install(frm);
	},
});
