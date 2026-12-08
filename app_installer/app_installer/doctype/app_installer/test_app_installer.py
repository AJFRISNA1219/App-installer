import os
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

try:
	import frappe as _real_frappe  # noqa: F401
	HAS_REAL_FRAPPE = True
except ImportError:
	HAS_REAL_FRAPPE = False


def _install_local_stubs():
	"""Install lightweight Frappe stubs when running tests outside a bench."""
	docs_db = {}

	class ValidationError(Exception):
		pass

	class PermissionError(Exception):
		pass

	frappe = types.ModuleType("frappe")
	frappe.__version__ = "16.55.2"
	frappe._ = lambda s: s
	frappe.ValidationError = ValidationError
	frappe.PermissionError = PermissionError
	frappe.local = types.SimpleNamespace(site="erp.localhost")
	frappe.session = types.SimpleNamespace(user="Administrator")
	frappe.throw = lambda msg, exc=ValidationError: (_ for _ in ()).throw(exc(msg))
	frappe.whitelist = lambda *a, **kw: (lambda fn: fn)
	frappe.get_roles = lambda user=None: getattr(frappe.local, "user_roles", ["System Manager"])
	frappe.get_installed_apps = lambda: getattr(frappe.local, "installed_apps", ["frappe", "erpnext"])
	frappe.enqueue = MagicMock()
	frappe.db = types.SimpleNamespace(
		commit=MagicMock(),
		exists=lambda dt, name=None: name in docs_db if dt == "App Installer" else False,
	)

	def only_for(roles):
		allowed = {roles} if isinstance(roles, str) else set(roles)
		current = set(frappe.get_roles())
		if not allowed.intersection(current):
			raise PermissionError("Not permitted")

	frappe.only_for = only_for

	class Document:
		def __init__(self, *args, **kwargs):
			for k, v in kwargs.items():
				setattr(self, k, v)

		def check_permission(self, ptype="read"):
			return True

		def save(self):
			if not getattr(self, "name", None) and getattr(self, "app_name", None):
				self.name = self.app_name
			docs_db[self.name] = self
			return self

		def insert(self):
			return self.save()

		def db_set(self, field, value):
			setattr(self, field, value)
			docs_db[self.name] = self

	def _get_doc(dt, name=None):
		if isinstance(dt, dict):
			return AppInstaller(**dt)
		return docs_db[name]

	frappe.get_doc = _get_doc

	utils_mod = types.ModuleType("frappe.utils")
	utils_mod.get_bench_path = lambda: "/tmp/frappe-bench"
	frappe.utils = utils_mod

	model_mod = types.ModuleType("frappe.model")
	doc_mod = types.ModuleType("frappe.model.document")
	doc_mod.Document = Document

	sys.modules.update(
		{
			"frappe": frappe,
			"frappe.utils": utils_mod,
			"frappe.model": model_mod,
			"frappe.model.document": doc_mod,
		}
	)
	return docs_db


if not HAS_REAL_FRAPPE:
	_DOCS_DB = _install_local_stubs()
else:
	_DOCS_DB = None

import frappe
from app_installer.app_installer.doctype.app_installer.app_installer import (
	AppInstaller,
	_ensure_app_in_apps_txt,
	_get_dependency_branch,
	_read_required_apps,
	_run_install_job,
	add_new_app,
	derive_app_name_from_repo,
	enqueue_install,
	grant_app_access,
	parse_grant_roles,
	validate_app_installer_inputs,
)
from app_installer.permissions import has_app_permission


class TestAppInstaller(unittest.TestCase):
	def setUp(self):
		if not HAS_REAL_FRAPPE:
			_DOCS_DB.clear()
			frappe.local.user_roles = ["System Manager"]
			frappe.local.installed_apps = ["frappe", "erpnext"]
			frappe.enqueue.reset_mock()
			frappe.db.commit.reset_mock()

	def test_valid_github_urls_pass(self):
		valid_urls = [
			"https://github.com/JeeshanAakila/ERPNext_Master",
			"https://github.com/JeeshanAakila/ERPNext_Master.git",
			"https://github.com/frappe/erpnext/",
			"https://github.com/my-org_1/my.custom-app.git",
		]
		for url in valid_urls:
			validate_app_installer_inputs("sl_bank_reconciliation", url, "main")

	def test_rejects_invalid_and_shell_injection_urls(self):
		invalid_urls = [
			"",
			"http://github.com/org/repo",
			"file:///tmp/repo",
			"git@github.com:org/repo.git",
			"https://gitlab.com/org/repo.git",
			"https://github.com/org/repo.git;rm -rf /",
			"https://github.com/org/repo$(whoami)",
			"https://github.com/org/repo`id`",
			"https://github.com/org/repo | cat /etc/passwd",
			"https://github.com/org/../repo",
			"https://github.com/org/repo\n",
		]
		for url in invalid_urls:
			with self.subTest(url=url):
				with self.assertRaises(frappe.ValidationError):
					validate_app_installer_inputs("my_app", url, "main")

	def test_rejects_invalid_app_names(self):
		invalid_names = [
			"",
			"MyApp",
			"my-app",
			"1app",
			"my app",
			"app;ls",
			"app\n",
		]
		for app_name in invalid_names:
			with self.subTest(app_name=app_name):
				with self.assertRaises(frappe.ValidationError):
					validate_app_installer_inputs(app_name, "https://github.com/org/repo.git", "main")

	def test_rejects_invalid_branches(self):
		invalid_branches = [
			"",
			"../main",
			"feature/../secret",
			"main;whoami",
			"main $(id)",
			"main\n",
		]
		for branch in invalid_branches:
			with self.subTest(branch=branch):
				with self.assertRaises(frappe.ValidationError):
					validate_app_installer_inputs("my_app", "https://github.com/org/repo.git", branch)

		# Valid branches with slashes/dots/hyphens pass
		validate_app_installer_inputs("my_app", "https://github.com/org/repo.git", "release/v1.0-rc1")

	def test_system_manager_permission_enforcement(self):
		if HAS_REAL_FRAPPE:
			prev_user = frappe.session.user
			try:
				frappe.set_user("Guest")
				self.assertFalse(has_app_permission())
				with self.assertRaises(frappe.PermissionError):
					enqueue_install("nonexistent_app")
			finally:
				frappe.set_user(prev_user)
			return

		doc = AppInstaller(
			name="sl_bank_reconciliation",
			app_name="sl_bank_reconciliation",
			repo_link="https://github.com/JeeshanAakila/ERPNext_Master.git",
			branch="main",
			status="Not Installed",
		)
		doc.save()

		frappe.local.user_roles = ["Accounts User"]
		self.assertFalse(has_app_permission())
		with self.assertRaises(frappe.PermissionError):
			enqueue_install("sl_bank_reconciliation")

		frappe.local.user_roles = ["System Manager"]
		self.assertTrue(has_app_permission())
		res = enqueue_install("sl_bank_reconciliation")
		self.assertEqual(res["status"], "Installing")
		frappe.enqueue.assert_called_once()

		# Duplicate enqueue while Installing is rejected
		with self.assertRaises(frappe.ValidationError):
			enqueue_install("sl_bank_reconciliation")

	def test_run_install_job_executes_bench_without_shell(self):
		if HAS_REAL_FRAPPE:
			return

		doc = AppInstaller(
			name="sl_bank_reconciliation",
			app_name="sl_bank_reconciliation",
			repo_link="https://github.com/JeeshanAakila/ERPNext_Master.git",
			branch="main",
			status="Installing",
		)
		doc.save()

		fake_result = subprocess.CompletedProcess(args=["bench"], returncode=0, stdout="OK\n", stderr="")
		with (
			patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", return_value=fake_result) as mock_run,
			patch("app_installer.app_installer.doctype.app_installer.app_installer.os.path.isdir", return_value=False),
			patch("app_installer.app_installer.doctype.app_installer.app_installer._read_required_apps", return_value=[]),
			patch("app_installer.app_installer.doctype.app_installer.app_installer._ensure_app_in_apps_txt", return_value=True),
		):
			_run_install_job("sl_bank_reconciliation")

		self.assertEqual(doc.status, "Installed")
		self.assertEqual(mock_run.call_count, 6)
		for call in mock_run.call_args_list:
			self.assertFalse(call.kwargs.get("shell", False))
			self.assertFalse(call.kwargs.get("check", True))
			self.assertIsInstance(call.args[0], list)

	def test_run_install_job_skips_existing_and_marks_failed_on_error(self):
		if HAS_REAL_FRAPPE:
			return

		doc = AppInstaller(
			name="sl_bank_reconciliation",
			app_name="sl_bank_reconciliation",
			repo_link="https://github.com/JeeshanAakila/ERPNext_Master.git",
			branch="main",
			status="Installing",
		)
		doc.save()
		frappe.local.installed_apps = ["frappe", "erpnext", "sl_bank_reconciliation"]

		results = [
			subprocess.CompletedProcess(args=["bench"], returncode=0, stdout="backup ok\n", stderr=""),
			subprocess.CompletedProcess(args=["bench"], returncode=1, stdout="", stderr="migrate failed\n"),
		]
		with (
			patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", side_effect=results) as mock_run,
			patch("app_installer.app_installer.doctype.app_installer.app_installer.os.path.isdir", return_value=True),
			patch("app_installer.app_installer.doctype.app_installer.app_installer._read_required_apps", return_value=[]),
			patch("app_installer.app_installer.doctype.app_installer.app_installer._ensure_app_in_apps_txt", return_value=False),
		):
			_run_install_job("sl_bank_reconciliation")

		self.assertEqual(doc.status, "Failed")
		self.assertEqual(mock_run.call_count, 2)
		self.assertIn("Skipped (already present).", doc.log)
		self.assertIn("migrate failed", doc.log)

	def test_ensure_app_in_apps_txt_handles_missing_newline_and_duplicates(self):
		with tempfile.TemporaryDirectory() as tmpdir:
			sites_dir = os.path.join(tmpdir, "sites")
			os.makedirs(sites_dir, exist_ok=True)
			apps_txt = os.path.join(sites_dir, "apps.txt")
			with open(apps_txt, "w", encoding="utf-8") as fh:
				fh.write("frappe\nerpnext")  # no trailing newline

			self.assertTrue(_ensure_app_in_apps_txt(tmpdir, "erpnext_sri_lanka"))
			self.assertFalse(_ensure_app_in_apps_txt(tmpdir, "erpnext_sri_lanka"))
			with open(apps_txt, encoding="utf-8") as fh:
				self.assertEqual(fh.read(), "frappe\nerpnext\nerpnext_sri_lanka\n")

	def test_read_required_apps_and_fetches_missing_dependency(self):
		if HAS_REAL_FRAPPE:
			return

		with tempfile.TemporaryDirectory() as tmpdir:
			hooks_dir = os.path.join(tmpdir, "apps", "worksight_hrms", "worksight_hrms")
			os.makedirs(hooks_dir, exist_ok=True)
			os.makedirs(os.path.join(tmpdir, "apps", "erpnext"), exist_ok=True)
			with open(os.path.join(hooks_dir, "hooks.py"), "w", encoding="utf-8") as fh:
				fh.write('app_name = "worksight_hrms"\nrequired_apps = ["frappe/erpnext", "hrms"]\n')

			self.assertEqual(_read_required_apps(tmpdir, "worksight_hrms"), ["erpnext", "hrms"])

			doc = AppInstaller(
				name="worksight_hrms",
				app_name="worksight_hrms",
				repo_link="https://github.com/AfhamSathath/worksight_hrms",
				branch="main",
				status="Installing",
			)
			doc.save()

			fake_result = subprocess.CompletedProcess(args=["bench"], returncode=0, stdout="OK\n", stderr="")
			with (
				patch("app_installer.app_installer.doctype.app_installer.app_installer.get_bench_path", return_value=tmpdir),
				patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", return_value=fake_result) as mock_run,
			):
				_run_install_job("worksight_hrms")

			self.assertEqual(doc.status, "Installed")
			cmds = [call.args[0] for call in mock_run.call_args_list]
			self.assertTrue(any("get-app" in cmd and "hrms" in cmd and "version-16" in cmd for cmd in cmds))
			self.assertTrue(any("install-app" in cmd and "hrms" in cmd and "--force" in cmd for cmd in cmds))
			self.assertTrue(any("install-app" in cmd and "worksight_hrms" in cmd and "--force" in cmd for cmd in cmds))
			hrms_idx = next(i for i, cmd in enumerate(cmds) if "install-app" in cmd and "hrms" in cmd)
			ws_idx = next(i for i, cmd in enumerate(cmds) if "install-app" in cmd and "worksight_hrms" in cmd)
			self.assertLess(hrms_idx, ws_idx)
			self.assertTrue(all("--resolve-deps" not in cmd for cmd in cmds))
			self.assertTrue(any("build" in cmd and "hrms" in cmd for cmd in cmds))

	def test_get_dependency_branch_matches_erpnext_version_for_hrms(self):
		if HAS_REAL_FRAPPE:
			return

		fake_erpnext = types.ModuleType("erpnext")
		fake_erpnext.__version__ = "16.54.0"
		fake_ls_remote = subprocess.CompletedProcess(
			args=["git"],
			returncode=0,
			stdout=(
				"26789f7\trefs/tags/v16.54.0\n"
				"a010323\trefs/tags/v16.54.1\n"
				"a010323\trefs/tags/v16.54.1^{}\n"
			),
			stderr="",
		)
		with (
			patch.dict(sys.modules, {"erpnext": fake_erpnext}),
			patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", return_value=fake_ls_remote),
		):
			self.assertEqual(_get_dependency_branch("hrms", "/tmp/frappe-bench"), "v16.54.1")

	def test_hooks_route_matches_frappe_major_version(self):
		if HAS_REAL_FRAPPE:
			return

		import importlib
		import app_installer.hooks as hooks_mod

		for version, expected_route in [
			("13.52.1", "/app/app-installer"),
			("14.80.0", "/app/app-installer"),
			("15.45.2", "/app/app-installer"),
			("16.63.1", "/desk/app-installer"),
		]:
			with patch.object(frappe, "__version__", version):
				importlib.reload(hooks_mod)
				self.assertEqual(hooks_mod.add_to_apps_screen[0]["route"], expected_route)

	def test_legacy_cli_flag_fallback_retries_without_unsupported_flags(self):
		if HAS_REAL_FRAPPE:
			return

		doc = AppInstaller(
			name="sl_bank_reconciliation",
			app_name="sl_bank_reconciliation",
			repo_link="https://github.com/JeeshanAakila/ERPNext_Master.git",
			branch="main",
			status="Installing",
		)
		doc.save()

		def fake_run(cmd, **kwargs):
			if "--skip-assets" in cmd:
				return subprocess.CompletedProcess(
					args=cmd, returncode=2, stdout="", stderr="Error: No such option: --skip-assets\n"
				)
			if "--force" in cmd:
				return subprocess.CompletedProcess(
					args=cmd, returncode=2, stdout="", stderr="Error: No such option: --force\n"
				)
			return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="OK\n", stderr="")

		with (
			patch("app_installer.app_installer.doctype.app_installer.app_installer.subprocess.run", side_effect=fake_run) as mock_run,
			patch("app_installer.app_installer.doctype.app_installer.app_installer.os.path.isdir", return_value=False),
			patch("app_installer.app_installer.doctype.app_installer.app_installer._read_required_apps", return_value=[]),
			patch("app_installer.app_installer.doctype.app_installer.app_installer._ensure_app_in_apps_txt", return_value=True),
		):
			_run_install_job("sl_bank_reconciliation")

		self.assertEqual(doc.status, "Installed")
		cmds = [call.args[0] for call in mock_run.call_args_list]
		self.assertTrue(any("get-app" in cmd and "--skip-assets" not in cmd for cmd in cmds))
		self.assertTrue(any("install-app" in cmd and "--force" not in cmd for cmd in cmds))

	def test_derive_app_name_and_add_new_app_with_access(self):
		self.assertEqual(
			derive_app_name_from_repo("https://github.com/sivathees/erpnext_sri_lanka.git"),
			"erpnext_sri_lanka",
		)
		self.assertEqual(derive_app_name_from_repo("https://github.com/org/my-cool.app/"), "my_cool_app")
		self.assertEqual(parse_grant_roles(" System Manager, HR Manager , System Manager "), ["System Manager", "HR Manager"])
		self.assertEqual(parse_grant_roles(""), ["System Manager"])

		if HAS_REAL_FRAPPE:
			return

		doc = AppInstaller(
			repo_link=" https://github.com/AfhamSathath/worksight_hrms.git ",
			app_name="",
			branch="",
		)
		doc.before_validate()
		doc.validate()
		self.assertEqual(doc.app_name, "worksight_hrms")
		self.assertEqual(doc.branch, "main")

		res = add_new_app(
			repo_link="https://github.com/AfhamSathath/worksight_hrms.git",
			grant_roles="System Manager, HR Manager",
			install_now=0,
		)
		self.assertEqual(res["name"], "worksight_hrms")
		self.assertEqual(res["status"], "Not Installed")

		# Updating existing entry and queueing install works cleanly
		res2 = add_new_app(
			repo_link="https://github.com/AfhamSathath/worksight_hrms.git",
			branch="main",
			grant_roles="System Manager, HR Manager",
			install_now=1,
		)
		self.assertEqual(res2["status"], "Installing")
		frappe.enqueue.assert_called_once()

		# Stuck Installing rejects normal enqueue, allows force_retry=1
		with self.assertRaises(frappe.ValidationError):
			enqueue_install("worksight_hrms")
		retry_res = enqueue_install("worksight_hrms", force_retry=1)
		self.assertEqual(retry_res["status"], "Installing")

		# grant_app_access configures access and logs result
		access_res = grant_app_access("worksight_hrms", roles="System Manager, HR User")
		self.assertEqual(access_res["roles"], ["System Manager", "HR User"])
		self.assertIn("Configure App Access", _DOCS_DB["worksight_hrms"].log)


if __name__ == "__main__":
	unittest.main(verbosity=2)
