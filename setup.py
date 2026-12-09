from setuptools import find_packages, setup

with open("requirements.txt") as f:
	install_requires = f.read().strip().split("\n")

# get version from __version__ variable in apnaklub_mobile_app/__init__.py
from apnaklub_mobile_app import __version__ as version

setup(
	name="apnaklub_mobile_app",
	version=version,
	description="Apnaclub app",
	author="Nirali Satapara",
	author_email="nirali@ascratech.com",
	packages=find_packages(),
	zip_safe=False,
	include_package_data=True,
	install_requires=install_requires,
)
