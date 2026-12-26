/* Anchor the SDK include directory as a Clang target without compiling
   any device fixtures. Check the C layouts assumed by the typed clients. */
#include "asys_ir.h"
#include "asys_queue.h"
#include "asys_device.h"

_Static_assert(sizeof(void *) == 8, "Systems SDK requires a 64-bit host");
_Static_assert(sizeof(ASField) == 32, "ASField ABI mismatch");
_Static_assert(sizeof(ASOp) == 40, "ASOp ABI mismatch");
_Static_assert(sizeof(ASResult) == 280, "ASResult ABI mismatch");
_Static_assert(sizeof(AQLayout) == 48, "AQLayout ABI mismatch");
_Static_assert(sizeof(AVSpec) == 72, "AVSpec ABI mismatch");
