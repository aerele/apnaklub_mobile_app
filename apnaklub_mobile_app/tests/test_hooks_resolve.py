# Copyright (c) 2026, Nirali Satapara and contributors
# For license information, please see license.txt

"""Every dotted path and file the app registers in hooks.py and patches.txt must resolve.

A hook that fails to import only breaks when its event fires, so a framework upgrade that removes a symbol
goes unnoticed until then. This walks the registrations and imports each target up front.
"""

import importlib
from pathlib import Path

import frappe
from frappe.modules.patch_handler import get_patches_from_app
from frappe.tests import IntegrationTestCase

APP = "apnaklub_mobile_app"
APP_PATH = Path(frappe.get_app_path(APP))

# Modules known not to import yet, mapped to the reason. Each entry must name one module and carry its
# reason, so a new failure is never hidden and a fixed module is reported (see the test below).
EXPECTED_IMPORT_FAILURES = {}


def app_hooks(hook):
	"""The values the app itself registers for `hook` (get_hooks merges every installed app)."""
	return frappe.get_hooks(hook, app_name=APP)


def flatten(value):
	"""Dotted paths held in nested dicts, lists and strings of a hook value."""
	if isinstance(value, dict):
		for item in value.values():
			yield from flatten(item)
	elif isinstance(value, list | tuple | set):
		for item in value:
			yield from flatten(item)
	elif isinstance(value, str):
		yield value


def module_of(dotted_path):
	return dotted_path.rsplit(".", 1)[0]


def doc_event_paths():
	return sorted(set(flatten(app_hooks("doc_events"))))


def own_paths(paths):
	"""Paths in this app: other apps' hooks are theirs to test."""
	return sorted(path for path in paths if path.split(".")[0] == APP)


class TestHooksResolve(IntegrationTestCase):
	def assert_resolves(self, dotted_path):
		"""The callable imports, unless its module is on the expected failure list."""
		module = module_of(dotted_path)
		if module in EXPECTED_IMPORT_FAILURES:
			with self.assertRaisesRegex(
				ImportError,
				"update_packed_item_details",
				msg=f"{module} imports now: {EXPECTED_IMPORT_FAILURES[module]}",
			):
				importlib.import_module(module)
			return
		self.assertTrue(callable(frappe.get_attr(dotted_path)), dotted_path)

	def test_app_registers_hooks_to_check(self):
		# guards the walk itself: an empty hook list would let every test below pass vacuously
		self.assertTrue(doc_event_paths())
		self.assertTrue(own_paths(flatten(app_hooks("scheduler_events"))))
		self.assertTrue(own_paths(flatten(app_hooks("override_whitelisted_methods"))))

	def test_doc_events_resolve(self):
		for path in own_paths(doc_event_paths()):
			with self.subTest(path=path):
				self.assert_resolves(path)

	def test_override_whitelisted_methods_resolve(self):
		overrides = app_hooks("override_whitelisted_methods")
		for original, override in overrides.items():
			with self.subTest(original=original):
				# the overridden core method exists, and so does its replacement
				self.assertTrue(callable(frappe.get_attr(original)), original)
				for path in own_paths(flatten(override)):
					self.assert_resolves(path)

	def test_override_doctype_class_resolve(self):
		for doctype, paths in app_hooks("override_doctype_class").items():
			for path in flatten(paths):
				with self.subTest(doctype=doctype, path=path):
					self.assertTrue(callable(frappe.get_attr(path)), path)

	def test_extend_doctype_class_resolve(self):
		for doctype, paths in app_hooks("extend_doctype_class").items():
			for path in flatten(paths):
				with self.subTest(doctype=doctype, path=path):
					self.assertTrue(isinstance(frappe.get_attr(path), type), path)

	def test_scheduler_events_resolve(self):
		for path in own_paths(flatten(app_hooks("scheduler_events"))):
			with self.subTest(path=path):
				self.assert_resolves(path)

	def test_before_tests_resolves(self):
		for path in flatten(app_hooks("before_tests")):
			with self.subTest(path=path):
				self.assertTrue(callable(frappe.get_attr(path)), path)

	def test_after_install_resolves(self):
		for path in flatten(app_hooks("after_install")):
			with self.subTest(path=path):
				self.assertTrue(callable(frappe.get_attr(path)), path)

	def test_doctype_js_files_exist(self):
		for doctype, relative_paths in app_hooks("doctype_js").items():
			for relative_path in flatten(relative_paths):
				with self.subTest(doctype=doctype, path=relative_path):
					# the same lookup the form loader uses: relative to the app folder
					js_file = Path(frappe.get_app_path(APP, *relative_path.strip("/").split("/")))
					self.assertTrue(js_file.is_file(), f"{doctype}: {relative_path}")

	def test_patches_resolve(self):
		patches = get_patches_from_app(APP)
		self.assertTrue(patches)
		for line in patches:
			patch_path = line.split(maxsplit=1)[0]
			if patch_path.startswith("execute:"):
				continue
			with self.subTest(patch=patch_path):
				module = importlib.import_module(patch_path)
				self.assertTrue(callable(module.execute), f"{patch_path} has no execute()")
				self.assertTrue(Path(module.__file__).is_file())
