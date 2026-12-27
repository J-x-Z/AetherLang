/* Emit the whole in-memory representation only after the timed runs. */
#include <stdio.h>
#include <stdint.h>
#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

int cons_emit(const void *p, uint64_t n) {
    if (fflush(stdout) || n > SIZE_MAX) return 67;
#ifdef _WIN32
    if (_setmode(_fileno(stdout), _O_BINARY) == -1) return 67;
#endif
    return fwrite(p, 1, (size_t)n, stdout) == n && fflush(stdout) == 0 ? 0 : 67;
}
