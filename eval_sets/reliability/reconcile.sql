-- Independently specified expected texts. The demo uses four tokens per chunk, no overlap.
WITH expected(notice,rev,seq,body) AS (VALUES
 ('R10',0,0,'alpha lake cedar hill'), ('R10',0,1,'delta maple jade dusk'),
 ('R20',0,0,'wind birch seed pearl'), ('R20',0,1,'near hill pale sky'),
 ('R10',1,0,'alpha lake cedar hill'), ('R10',1,1,'delta maple jade dawn'),
 ('R30',0,0,'reef pond swan cloud'), ('R30',0,1,'haze wood tree island')
), missing AS (
 SELECT * FROM expected EXCEPT SELECT notice,rev,seq,body FROM chunks
), extra AS (
 SELECT notice,rev,seq,body FROM chunks EXCEPT SELECT * FROM expected
), duplicates AS (
 SELECT notice,rev,seq FROM chunks GROUP BY notice,rev,seq HAVING COUNT(*)>1
), wanted(notice,rev) AS (VALUES ('R10',1),('R20',0),('R30',0)),
lost_active AS (SELECT * FROM wanted EXCEPT SELECT notice,rev FROM active_revisions),
stale_active AS (SELECT notice,rev FROM active_revisions EXCEPT SELECT * FROM wanted),
incomplete AS (
 SELECT r.notice,r.rev FROM revisions r LEFT JOIN chunks c USING(notice,rev)
 GROUP BY r.notice,r.rev HAVING COUNT(c.seq)<>r.chunk_count
)
SELECT (SELECT COUNT(*) FROM revisions) AS revisions,
       (SELECT COUNT(*) FROM chunks) AS chunks,
       (SELECT COUNT(*) FROM active_revisions) AS active,
       (SELECT COUNT(*) FROM missing) AS missing,
       (SELECT COUNT(*) FROM extra) AS extra,
       (SELECT COUNT(*) FROM duplicates) AS duplicates,
       (SELECT COUNT(*) FROM incomplete) AS incomplete,
       (SELECT COUNT(*) FROM lost_active) AS lost_active,
       (SELECT COUNT(*) FROM stale_active) AS stale_active;
