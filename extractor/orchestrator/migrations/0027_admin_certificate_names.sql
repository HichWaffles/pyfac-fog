-- The admin app's Certificates page (admin/app/certificates), 2026-10-29: the names students wrote that the model
-- matched to a certificate or found not to be one, beside the catalogue (admin_certificates, migration 0025). Names of
-- certificates only, never who wrote them.

SET search_path = resume_extractor, public;

GRANT SELECT ON certificate_names TO pyfac_admin;
