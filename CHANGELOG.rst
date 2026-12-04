Change Log
##########

..
   All enhancements and patches to partner_catalog will be documented
   in this file.  It adheres to the structure of https://keepachangelog.com/ ,
   but in reStructuredText instead of Markdown (for ease of incorporation into
   Sphinx documentation and the PyPI description).

   This project adheres to Semantic Versioning (https://semver.org/).

.. There should always be an "Unreleased" section for changes pending release.

Unreleased
**********

* fix: load the package's pt_PT catalog in the LMS and CMS, so invitation emails are sent in Portuguese. The theme and platform catalogs keep priority: a msgid they also translate uses their translation
* fix: enroll learners with the open mode the course actually offers (audit or honor) instead of a hardcoded "audit", which crashed catalog course enrollment on honor-mode courses
* feat: add a catalog ``visibility`` (``public``, ``link_only``, ``invitation_only``; staff only, like Self Enrollment) that decides who sees a catalog on the Learning Paths list and who can open it from its link, so self-enrollment catalogs are no longer listed for every user. The migration makes self-enrollment catalogs Link only and the others Invitation only; new catalogs are Invitation only, which cannot have Self Enrollment on (API 400, admin and model validation). New learner endpoint ``GET catalogs/by-link/<org>/<slug>/`` and new ``visibility``, ``can_join`` and ``join_blocker`` fields. ``catalogs/<id>/``, its actions and ``catalogs/<id>/courses/`` now answer 404 for a catalog the user cannot open (the course list used to answer for any catalog), and joining without an invitation answers 403 ``invitation_required`` instead of 400. The course search (``can_access_catalog``) follows the visibility instead of Self Enrollment, so anonymous users no longer see the courses of self-enrollment catalogs, and invited users now see the courses of the catalogs they are invited to
* fix(admin): keep base_catalog pre-filled after "Save and add another" in BaseCatalogCourseAdmin
