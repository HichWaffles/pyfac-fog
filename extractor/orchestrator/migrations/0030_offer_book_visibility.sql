-- PFE books students can see (2026-11-13). A book is public (students see it, on the site's dashboard, with its
-- offers ranked by their resume and the original file to download) or private (only its sponsor's recruiters and
-- admins). The user's rule: a book an admin uploads is public at once; a recruiter's is private until they, or an
-- admin, make it public (recruiters also upload postings only to find matches). Switchable both ways, by either.
-- Admins upload a book for one sponsor from the admin app, so sponsor_id is set for those too (still null for a book
-- an admin sends from the recruiting site, as before).
SET search_path = resume_extractor, public;

ALTER TABLE offer_books ADD COLUMN IF NOT EXISTS public boolean NOT NULL DEFAULT false;
ALTER TABLE offer_books ADD COLUMN IF NOT EXISTS public_by text;
ALTER TABLE offer_books ADD COLUMN IF NOT EXISTS public_at timestamptz;

-- Columns appended: CREATE OR REPLACE keeps the old ones in place. blob_key and content_type: the original file,
-- which students download from a public book.
CREATE OR REPLACE VIEW recruit_offer_books AS
  SELECT b.id, b.job_id, b.sponsor_id, b.uploaded_by, b.filename, b.created_at, j.status, j.phase, j.error_code,
         j.completed_at, (SELECT count(*)::int FROM offers o WHERE o.job_id = b.job_id) AS offers,
         b.public, b.public_by, b.public_at, j.blob_key, j.content_type
  FROM offer_books b JOIN jobs j ON j.id = b.job_id
  WHERE b.hidden_at IS NULL;

GRANT UPDATE (public, public_by, public_at) ON offer_books TO pyfac_retrieval;

ALTER TABLE recruit_events DROP CONSTRAINT IF EXISTS recruit_events_action_check;
ALTER TABLE recruit_events ADD CONSTRAINT recruit_events_action_check CHECK (action IN (
  'signin', 'joined', 'list', 'profile', 'file', 'download_all', 'denied', 'offer_upload', 'offer_match', 'offer_edit',
  'offer_hide', 'offer_visibility'));

-- A student downloading a public book through the data API is recorded like their own CV's reads, as 'book', and
-- limited apart (data_api/app.py BOOK_LIMITS).
ALTER TABLE file_reads DROP CONSTRAINT IF EXISTS file_reads_what_check;
ALTER TABLE file_reads ADD CONSTRAINT file_reads_what_check CHECK (what IN ('file', 'profile', 'book'));

-- The admin app's sponsor list counts each sponsor's books, public and private (the books themselves it reads
-- through pyfac-retrieval).
GRANT SELECT ON recruit_offer_books TO pyfac_admin;
