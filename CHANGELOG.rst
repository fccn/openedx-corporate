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

* feat: compute completion rates and certificate counts from passed certificates of the catalog's active learners (``completion_rate`` and ``certified`` change meaning at course, catalog and learner level); removed the ``CP_COURSE_COMPLETION_TTL`` and ``CP_CATALOG_COMPLETION_TTL`` settings, which no longer have any effect
* fix: load the package's pt_PT catalog in the LMS and CMS, so invitation emails are sent in Portuguese. The theme and platform catalogs keep priority: a msgid they also translate uses their translation
* fix: enroll learners with the open mode the course actually offers (audit or honor) instead of a hardcoded "audit", which crashed catalog course enrollment on honor-mode courses
* fix(admin): keep base_catalog pre-filled after "Save and add another" in BaseCatalogCourseAdmin
* fix: ``available_courses`` no longer lists course runs whose end date has passed, and ``add_courses`` rejects them with a 400 (``course_ids``). Runs with no end date are still offered. Runs already in a catalog stay there whatever their dates, but once removed an ended run cannot be added back
