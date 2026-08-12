-- Complete the integer-revision optimistic-lock baseline for mutable child
-- rows that were left out of 0001. Existing rows start at revision 1; every
-- subsequent caption/checklist write increments the value in the same CAS.

ALTER TABLE checklist_items
    ADD COLUMN revision INTEGER NOT NULL DEFAULT 1;

ALTER TABLE attachments
    ADD COLUMN revision INTEGER NOT NULL DEFAULT 1;
