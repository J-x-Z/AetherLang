"""Two trusted direct-IR implementations of pgo.aeth with its source locations."""


def source(intrinsics):
    # Identical unsigned, wrapping arithmetic. Neither variant speculates a
    # memory access, uses no-wrap flags, or assumes a particular host byte order.
    if intrinsics:
        rotate = "%rot = call i32 @llvm.fshl.i32(i32 %v, i32 %v, i32 11)"
        swap = "%swap = call i32 @llvm.bswap.i32(i32 %v)"
    else:
        rotate = """%l = shl i32 %v, 11
  %r = lshr i32 %v, 21
  %rot = or i32 %l, %r"""
        swap = """%a = shl i32 %v, 24
  %b = and i32 %v, 65280
  %c = shl i32 %b, 8
  %d = lshr i32 %v, 8
  %e = and i32 %d, 65280
  %f = lshr i32 %v, 24
  %g = or i32 %a, %c
  %h = or i32 %e, %f
  %swap = or i32 %g, %h"""
    return '''source_filename = "pgo.aeth"
declare i32 @llvm.fshl.i32(i32, i32, i32)
declare i32 @llvm.bswap.i32(i32)
define i32 @aq_step(i32 %v, i32 %op) !dbg !5 {
entry:
  switch i32 %op, label %xor [ i32 17, label %fast
                               i32 5, label %reverse ], !dbg !6
fast:
  '''+rotate+'''
  %mul = mul i32 %rot, 1664525
  %val = add i32 %mul, 1013904223
  ret i32 %val, !dbg !6
reverse:
  '''+swap+'''
  ret i32 %swap, !dbg !7
xor:
  %res = xor i32 %v, %op
  ret i32 %res, !dbg !8
}

!llvm.dbg.cu = !{!0}
!llvm.module.flags = !{!1}
!0 = distinct !DICompileUnit(language: DW_LANG_C, file: !2, producer: "pgo direct IR", isOptimized: true, runtimeVersion: 0, emissionKind: LineTablesOnly)
!1 = !{i32 2, !"Debug Info Version", i32 3}
!2 = !DIFile(filename: "pgo.aeth", directory: ".")
!3 = !{}
!4 = !DISubroutineType(types: !3)
!5 = distinct !DISubprogram(name: "aq_step", scope: !2, file: !2, line: 4, type: !4, scopeLine: 4, spFlags: DISPFlagDefinition, unit: !0)
!6 = !DILocation(line: 5, column: 5, scope: !5)
!7 = !DILocation(line: 6, column: 5, scope: !5)
!8 = !DILocation(line: 7, column: 5, scope: !5)
'''
