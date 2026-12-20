-- Code only; do not apply as part of Stage A1 review.
-- Existing table-level reader/writer privileges and RLS are unchanged.
BEGIN;
ALTER TABLE public.job_postings
  ADD COLUMN stage_a_classification text,
  ADD COLUMN stage_a_reason text,
  ADD CONSTRAINT stage_a_decision_pair CHECK (
      CASE
        WHEN stage_a_classification IS NULL THEN stage_a_reason IS NULL
        WHEN stage_a_reason IS NULL THEN false
        WHEN stage_a_classification = 'possible' THEN stage_a_reason IN ('confirm_student_requirement', 'confirm_study_evidence', 'confirm_hours', 'confirm_degree_experience', 'confirm_remaining_studies')
        WHEN stage_a_classification = 'relevant' THEN stage_a_reason = 'verified_student'
        WHEN stage_a_classification = 'excluded' THEN stage_a_reason IN
          ('not_reviewable_student', 'location_not_eligible', 'candidate_ineligible')
        ELSE false
      END
  );
COMMIT;
