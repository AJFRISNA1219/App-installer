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
	repo_path = repo_val.removeprefix("https://github.com/").rstrip("/")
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

	def validate(self):
		validate_app_installer_inputs(self.app_name, self.repo_link, self.branch)


@frappe.whitelist(methods=["POST"])
def enqueue_install(name: str) -> dict:
	"""Queue a long background job to install the requested GitHub Frappe app."""
	frappe.only_for("System Manager")

	doc = frappe.get_doc("App Installer", name)
	doc.check_permission("write")
	validate_app_installer_inputs(doc.app_name, doc.repo_link, doc.branch)

	if doc.status == "Installing":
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
						if isinstance(val, list | tuple):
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
						tag = ref.removeprefix("refs/tags/")
						patch_str = tag.removeprefix(prefix)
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
				[bench_cmd, "--site", site, "install-app", doc.app_name],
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

		for dep_app in deps_to_build:
			post_download_steps.insert(
				-1,
				(f"Build Dependency Assets ({dep_app})", [bench_cmd, "build", "--app", dep_app], False),
			)

		for title, cmd_list, should_skip in post_download_steps:
			if not run_step(title, cmd_list, should_skip):
				return

		doc.db_set("status", "Installed")
		frappe.db.commit()

	except Exception as exc:
		log_sections.append(f"=== Error ===\n{exc}")
		doc.db_set("log", "\n\n".join(log_sections))
		doc.db_set("status", "Failed")
		frappe.db.commit()
