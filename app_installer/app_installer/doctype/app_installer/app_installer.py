from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_bench_path

APP_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*\Z")
GITHUB_URL_PATTERN = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?/?\Z")
BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9_./-]+\Z")


def _strip_prefix(value: str, prefix: str) -> str:
	"""Strip prefix compatibly across Python 3.8+."""
	return value[len(prefix) :] if value.startswith(prefix) else value


def derive_app_name_from_repo(repo_link: str | None) -> str:
	"""Derive a valid lowercase Frappe app_name from a GitHub repository URL."""
	raw = (repo_link or "").strip().rstrip("/")
	if not raw or "/" not in raw:
		return ""
	repo_part = raw.rsplit("/", 1)[-1]
	if repo_part.endswith(".git"):
		repo_part = repo_part[:-4]
	normalized = re.sub(r"[^a-z0-9_]+", "_", repo_part.lower()).strip("_")
	if not normalized or not normalized[0].isalpha():
		return ""
	return normalized


def parse_grant_roles(grant_roles: str | None) -> list[str]:
	"""Parse comma/newline-separated role names, defaulting to System Manager."""
	roles: list[str] = []
	for token in re.split(r"[,\n]+", grant_roles or ""):
		role = token.strip()
		if role and role not in roles:
			roles.append(role)
	return roles or ["System Manager"]


def _require_app_installer_access(ptype: str = "write") -> None:
	"""Enforce App Installer access for Administrators, System Managers, or authorized roles."""
	roles = frappe.get_roles() or []
	if "Administrator" in roles or "System Manager" in roles:
		return
	has_perm = getattr(frappe, "has_permission", None)
	if callable(has_perm) and has_perm("App Installer", ptype):
		return
	frappe.only_for("System Manager")


def validate_app_installer_inputs(app_name: str | None, repo_link: str | None, branch: str | None) -> None:
	"""Validate app_name, GitHub HTTPS repo_link, and git branch against strict allowlists."""
	app_val = app_name or ""
	if not APP_NAME_PATTERN.match(app_val):
		frappe.throw(
			_("App Name must start with a lowercase letter and contain only lowercase letters, digits, and underscores.")
		)

	repo_val = repo_link or ""
	if not GITHUB_URL_PATTERN.match(repo_val):
		frappe.throw(
			_("Repository link must be a valid HTTPS GitHub URL (e.g. https://github.com/owner/repo.git).")
		)
	repo_path = _strip_prefix(repo_val, "https://github.com/").rstrip("/")
	owner_part, repo_part = repo_path.split("/", 1)
	if owner_part in (".", "..") or repo_part in (".", "..", ".git", "..git") or ".." in (owner_part, repo_part):
		frappe.throw(_("Repository owner and name cannot contain path traversal segments."))

	branch_val = branch or ""
	if ".." in branch_val or not BRANCH_PATTERN.match(branch_val):
		frappe.throw(
			_("Branch must contain only letters, digits, '.', '_', '/', or '-', and cannot contain '..'.")
		)


class AppInstaller(Document):
	"""DocType representing a standalone GitHub Frappe app to install via bench."""

	def before_validate(self):
		self.repo_link = (self.repo_link or "").strip()
		self.app_name = (self.app_name or "").strip()
		self.branch = (self.branch or "").strip() or "main"
		if not self.app_name and self.repo_link:
			derived = derive_app_name_from_repo(self.repo_link)
			if derived:
				self.app_name = derived

	def validate(self):
		validate_app_installer_inputs(self.app_name, self.repo_link, self.branch)


def _apply_app_access(app_name: str, grant_roles: str | None = None) -> dict:
	"""Unblock installed app modules and sync Desk Workspace/Icon roles for authorized roles."""
	target_roles = parse_grant_roles(grant_roles)
	summary = {
		"roles": target_roles,
		"modules": [],
		"unblocked_users": 0,
		"updated_workspaces": 0,
		"updated_icons": 0,
	}
	if not hasattr(frappe, "get_all") or not hasattr(frappe, "db") or not hasattr(frappe.db, "exists"):
		return summary

	valid_roles = [r for r in target_roles if frappe.db.exists("Role", r)]
	summary["roles"] = valid_roles
	if not valid_roles:
		return summary

	modules = frappe.get_all("Module Def", filters={"app_name": app_name}, pluck="name") or []
	summary["modules"] = list(modules)

	if modules:
		role_users = frappe.get_all(
			"Has Role",
			filters={"parenttype": "User", "role": ["in", valid_roles]},
			pluck="parent",
		)
		target_users = sorted(set(role_users or []))
		if target_users and frappe.db.exists("DocType", "Block Module"):
			blocked_rows = frappe.get_all(
				"Block Module",
				filters={"parent": ["in", target_users], "module": ["in", modules]},
				fields=["name", "parent"],
			)
			if blocked_rows:
				frappe.db.delete("Block Module", {"name": ["in", [r["name"] for r in blocked_rows]]})
				summary["unblocked_users"] = len({r["parent"] for r in blocked_rows})

		if frappe.db.exists("DocType", "Workspace"):
			workspaces = frappe.get_all(
				"Workspace",
				filters={"module": ["in", modules], "public": 1},
				pluck="name",
			)
			for ws_name in workspaces or []:
				ws_doc = frappe.get_doc("Workspace", ws_name)
				changed = False
				if getattr(ws_doc, "is_hidden", 0):
					ws_doc.is_hidden = 0
					changed = True
				existing_roles = {r.role for r in (getattr(ws_doc, "roles", None) or [])}
				if existing_roles:
					for role in valid_roles:
						if role not in existing_roles:
							ws_doc.append("roles", {"role": role})
							changed = True
				if changed:
					ws_doc.save(ignore_permissions=True)
					summary["updated_workspaces"] += 1

	if frappe.db.exists("DocType", "Desktop Icon"):
		icons = frappe.get_all("Desktop Icon", filters={"app": app_name}, fields=["name", "app", "icon_type"])
		for row in icons or []:
			icon_doc = frappe.get_doc("Desktop Icon", row["name"])
			changed = False
			if getattr(icon_doc, "hidden", 0) and getattr(icon_doc, "icon_type", "") != "App":
				icon_doc.hidden = 0
				changed = True
			existing_roles = {r.role for r in (getattr(icon_doc, "roles", None) or [])}
			if existing_roles:
				for role in valid_roles:
					if role not in existing_roles:
						icon_doc.append("roles", {"role": role})
						changed = True
			if changed:
				icon_doc.save(ignore_permissions=True)
				summary["updated_icons"] += 1

	if hasattr(frappe, "clear_cache"):
		frappe.clear_cache()
	frappe.db.commit()
	return summary


@frappe.whitelist(methods=["POST"])
def add_new_app(
	repo_link: str,
	app_name: str | None = None,
	branch: str | None = None,
	grant_roles: str | None = None,
	install_now: int | bool = 1,
) -> dict:
	"""Create or update an App Installer entry and optionally queue installation."""
	_require_app_installer_access("create")

	clean_repo = (repo_link or "").strip()
	clean_app = (app_name or "").strip() or derive_app_name_from_repo(clean_repo)
	clean_branch = (branch or "").strip() or "main"
	clean_roles = (grant_roles or "").strip() or "System Manager"
	validate_app_installer_inputs(clean_app, clean_repo, clean_branch)

	db_exists = getattr(getattr(frappe, "db", None), "exists", None)
	existing = bool(db_exists("App Installer", clean_app)) if callable(db_exists) else False
	if existing:
		doc = frappe.get_doc("App Installer", clean_app)
		doc.check_permission("write")
		if doc.status == "Installing":
			frappe.throw(_("Installation is already in progress for {0}.").format(doc.name))
		doc.repo_link = clean_repo
		doc.branch = clean_branch
		doc.grant_roles = clean_roles
		doc.save()
	else:
		doc = frappe.get_doc(
			{
				"doctype": "App Installer",
				"app_name": clean_app,
				"repo_link": clean_repo,
				"branch": clean_branch,
				"grant_roles": clean_roles,
				"status": "Not Installed",
			}
		)
		doc.check_permission("create")
		if hasattr(doc, "insert"):
			doc.insert()
		else:
			doc.save()

	frappe.db.commit()
	if int(install_now or 0):
		return enqueue_install(doc.name)
	return {"name": doc.name, "status": doc.status}


@frappe.whitelist(methods=["POST"])
def grant_app_access(name: str, roles: str | None = None) -> dict:
	"""Grant Desk & module access for an installed app to configured roles."""
	_require_app_installer_access("write")

	doc = frappe.get_doc("App Installer", name)
	doc.check_permission("write")
	if roles is not None:
		doc.grant_roles = (roles or "").strip() or "System Manager"
		doc.save()

	summary = _apply_app_access(doc.app_name, getattr(doc, "grant_roles", None))
	access_log = (
		f"=== Configure App Access ===\n"
		f"Roles: {', '.join(summary['roles']) or 'None matched'}\n"
		f"Modules: {', '.join(summary['modules']) or 'None'}\n"
		f"Users unblocked: {summary['unblocked_users']}, "
		f"Workspaces updated: {summary['updated_workspaces']}, "
		f"Desktop Icons updated: {summary['updated_icons']}"
	)
	existing_log = (doc.log or "").strip()
	doc.db_set("log", f"{existing_log}\n\n{access_log}" if existing_log else access_log)
	frappe.db.commit()
	return summary


@frappe.whitelist(methods=["POST"])
def enqueue_install(name: str, force_retry: int | bool = 0) -> dict:
	"""Queue a long background job to install the requested GitHub Frappe app."""
	_require_app_installer_access("write")

	doc = frappe.get_doc("App Installer", name)
	doc.check_permission("write")
	if hasattr(doc, "before_validate"):
		doc.before_validate()
	validate_app_installer_inputs(doc.app_name, doc.repo_link, doc.branch)

	if doc.status == "Installing" and not int(force_retry or 0):
		frappe.throw(_("Installation is already in progress for {0}.").format(doc.name))

	doc.status = "Installing"
	doc.log = "Queued installation...\n"
	doc.save()
	frappe.db.commit()

	frappe.enqueue(
		"app_installer.app_installer.doctype.app_installer.app_installer._run_install_job",
		queue="long",
		timeout=1800,
		app_doc_name=doc.name,
	)
	return {"name": doc.name, "status": doc.status}


def _read_required_apps(bench_dir: str, app_name: str) -> list[str]:
	"""Safely extract required_apps list from an app's hooks.py without importing it."""
	hooks_path = os.path.join(bench_dir, "apps", app_name, app_name, "hooks.py")
	if not os.path.isfile(hooks_path):
		return []
	try:
		with open(hooks_path, encoding="utf-8") as fh:
			tree = ast.parse(fh.read(), filename=hooks_path)
		for node in tree.body:
			if isinstance(node, ast.Assign):
				for target in node.targets:
					if isinstance(target, ast.Name) and target.id == "required_apps":
						val = ast.literal_eval(node.value)
						if isinstance(val, (list, tuple)):
							deps = []
							for item in val:
								if not isinstance(item, str):
									continue
								raw = item.strip().split("/")[-1]
								if APP_NAME_PATTERN.match(raw):
									deps.append(raw)
							return deps
	except Exception:
		return []
	return []


def _get_frappe_major_branch() -> str | None:
	"""Return the matching version branch (e.g. 'version-16') from frappe.__version__."""
	version = getattr(frappe, "__version__", "") or ""
	major = str(version).split(".", 1)[0].strip()
	if major.isdigit():
		return f"version-{major}"
	return None


def _get_dependency_branch(req_app: str, bench_dir: str) -> str | None:
	"""Pick a compatible tag/branch for official dependencies (e.g. match hrms to erpnext version)."""
	if req_app == "hrms":
		try:
			import erpnext

			erp_ver = str(getattr(erpnext, "__version__", "") or "")
			parts = erp_ver.split(".")
			if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
				prefix = f"v{parts[0]}.{parts[1]}."
				res = subprocess.run(
					["git", "ls-remote", "--tags", "https://github.com/frappe/hrms.git", f"{prefix}*"],
					cwd=bench_dir,
					capture_output=True,
					text=True,
					check=False,
					timeout=15,
				)
				if res.returncode == 0 and res.stdout:
					tags: list[tuple[int, str]] = []
					for line in res.stdout.splitlines():
						ref = line.split("\t")[-1].strip()
						if not ref.startswith("refs/tags/") or ref.endswith("^{}"):
							continue
						tag = _strip_prefix(ref, "refs/tags/")
						patch_str = _strip_prefix(tag, prefix)
						if patch_str.isdigit():
							tags.append((int(patch_str), tag))
					if tags:
						tags.sort(reverse=True)
						return tags[0][1]
		except Exception:
			pass
	return _get_frappe_major_branch()


def _ensure_app_in_apps_txt(bench_dir: str, app_name: str) -> bool:
	"""Ensure app_name is registered cleanly on its own line in sites/apps.txt."""
	apps_txt_path = os.path.join(bench_dir, "sites", "apps.txt")
	os.makedirs(os.path.dirname(apps_txt_path), exist_ok=True)
	existing: list[str] = []
	if os.path.isfile(apps_txt_path):
		with open(apps_txt_path, encoding="utf-8") as fh:
			existing = [line.strip() for line in fh.read().splitlines() if line.strip()]
	if app_name in existing:
		return False
	existing.append(app_name)
	with open(apps_txt_path, "w", encoding="utf-8") as fh:
		fh.write("\n".join(existing) + "\n")
	return True


def _resolve_bench_executable(bench_dir: str) -> str:
	"""Locate the bench CLI executable on PATH or inside the bench virtualenv."""
	which_bench = shutil.which("bench")
	if which_bench:
		return which_bench
	env_bench = os.path.join(bench_dir, "env", "bin", "bench")
	if os.path.isfile(env_bench):
		return env_bench
	return "bench"


def _format_step_output(title: str, cmd_list: list[str], result: subprocess.CompletedProcess) -> str:
	"""Format command invocation and captured stdout/stderr for the Shell log."""
	lines = [f"=== {title} ===", f"$ {' '.join(cmd_list)}"]
	if result.stdout:
		lines.append(result.stdout.rstrip())
	if result.stderr:
		lines.append(result.stderr.rstrip())
	lines.append(f"[exit code: {result.returncode}]")
	return "\n".join(lines)


def _run_install_job(app_doc_name: str) -> None:
	"""Background worker that backs up the site and installs a standalone Frappe app via bench."""
	doc = frappe.get_doc("App Installer", app_doc_name)
	log_sections: list[str] = []

	try:
		validate_app_installer_inputs(doc.app_name, doc.repo_link, doc.branch)

		bench_dir = get_bench_path()
		site = getattr(frappe.local, "site", None)
		if not site:
			raise RuntimeError("Current Frappe site could not be determined.")

		bench_cmd = _resolve_bench_executable(bench_dir)
		app_path = os.path.join(bench_dir, "apps", doc.app_name)
		installed_apps = set(frappe.get_installed_apps() or [])

		pre_install_steps = [
			("Site Backup", [bench_cmd, "--site", site, "backup"], False),
			(
				"Download Repository",
				[bench_cmd, "get-app", "--branch", doc.branch, "--skip-assets", doc.repo_link],
				os.path.isdir(app_path),
			),
		]
		post_download_steps = [
			(
				"Install App on Site",
				[bench_cmd, "--site", site, "install-app", doc.app_name, "--force"],
				doc.app_name in installed_apps,
			),
			("Run Site Migrate", [bench_cmd, "--site", site, "migrate"], False),
			("Build App Assets", [bench_cmd, "build", "--app", doc.app_name], False),
			("Clear Site Cache", [bench_cmd, "--site", site, "clear-cache"], False),
		]

		def run_step(title: str, cmd_list: list[str], should_skip: bool) -> bool:
			if should_skip:
				log_sections.append(f"=== {title} ===\nSkipped (already present).")
				doc.db_set("log", "\n\n".join(log_sections))
				frappe.db.commit()
				return True

			result = subprocess.run(
				cmd_list,
				cwd=bench_dir,
				capture_output=True,
				text=True,
				check=False,
			)
			stderr_lower = (result.stderr or "").lower()
			unsupported_flags = [
				flag for flag in ("--skip-assets", "--force")
				if flag in cmd_list and flag in (result.stderr or "")
			]
			if result.returncode != 0 and unsupported_flags and "no such option" in stderr_lower:
				cmd_list = [arg for arg in cmd_list if arg not in unsupported_flags]
				result = subprocess.run(
					cmd_list,
					cwd=bench_dir,
					capture_output=True,
					text=True,
					check=False,
				)
			log_sections.append(_format_step_output(title, cmd_list, result))
			doc.db_set("log", "\n\n".join(log_sections))
			frappe.db.commit()

			if result.returncode != 0:
				doc.db_set("status", "Failed")
				frappe.db.commit()
				return False
			return True

		for title, cmd_list, should_skip in pre_install_steps:
			if not run_step(title, cmd_list, should_skip):
				return

		deps_to_install: list[str] = []
		deps_to_build: list[str] = []
		seen_deps: set[str] = {doc.app_name}
		pending_deps = list(_read_required_apps(bench_dir, doc.app_name))
		while pending_deps:
			req_app = pending_deps.pop(0)
			if req_app in seen_deps:
				continue
			seen_deps.add(req_app)

			req_path = os.path.join(bench_dir, "apps", req_app)
			if not os.path.isdir(req_path):
				dep_branch = _get_dependency_branch(req_app, bench_dir)
				dep_cmd = [bench_cmd, "get-app"]
				if dep_branch:
					dep_cmd.extend(["--branch", dep_branch])
				dep_cmd.extend(["--skip-assets", req_app])
				if not run_step(f"Download Dependency ({req_app})", dep_cmd, False):
					return
			if req_app not in installed_apps:
				deps_to_install.append(req_app)
				deps_to_build.append(req_app)
			if _ensure_app_in_apps_txt(bench_dir, req_app):
				log_sections.append(f"=== Register Dependency ({req_app}) ===\nAdded '{req_app}' to sites/apps.txt.")
				doc.db_set("log", "\n\n".join(log_sections))
				frappe.db.commit()

			for nested_dep in _read_required_apps(bench_dir, req_app):
				if nested_dep not in seen_deps:
					pending_deps.append(nested_dep)

		if _ensure_app_in_apps_txt(bench_dir, doc.app_name):
			log_sections.append(f"=== Register App ===\nAdded '{doc.app_name}' to sites/apps.txt.")
			doc.db_set("log", "\n\n".join(log_sections))
			frappe.db.commit()

		# Install missing dependencies deepest-first so required_apps install cleanly with --force recovery
		for dep_app in reversed(deps_to_install):
			post_download_steps.insert(
				0,
				(
					f"Install Dependency ({dep_app})",
					[bench_cmd, "--site", site, "install-app", dep_app, "--force"],
					False,
				),
			)

		for dep_app in deps_to_build:
			post_download_steps.insert(
				-1,
				(f"Build Dependency Assets ({dep_app})", [bench_cmd, "build", "--app", dep_app], False),
			)

		for title, cmd_list, should_skip in post_download_steps:
			if not run_step(title, cmd_list, should_skip):
				return

		access_summary = _apply_app_access(doc.app_name, getattr(doc, "grant_roles", None))
		if access_summary["roles"] or access_summary["modules"]:
			log_sections.append(
				"=== Configure App Access ===\n"
				f"Roles: {', '.join(access_summary['roles']) or 'None'}\n"
				f"Modules: {', '.join(access_summary['modules']) or 'None'}\n"
				f"Users unblocked: {access_summary['unblocked_users']}, "
				f"Workspaces updated: {access_summary['updated_workspaces']}, "
				f"Desktop Icons updated: {access_summary['updated_icons']}"
			)
			doc.db_set("log", "\n\n".join(log_sections))

		doc.db_set("status", "Installed")
		frappe.db.commit()

	except Exception as exc:
		log_sections.append(f"=== Error ===\n{exc}")
		doc.db_set("log", "\n\n".join(log_sections))
		doc.db_set("status", "Failed")
		frappe.db.commit()
