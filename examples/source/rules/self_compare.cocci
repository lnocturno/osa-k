// Options: --no-includes
virtual report

@same@
identifier x;
position p;
@@
x@p == x

@script:python depends on report@
p << same.p;
@@
coccilib.report.print_report(p[0], "comparison with the same identifier")
