#include <stdint.h>
_Static_assert(sizeof(void *)==4, "compiler guest requires wasm32");
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <limits.h>
#include <stdarg.h>
// Source-level Core host ABI uses 64-bit lengths even for a WASI boot guest.
// Check every conversion before calling the guest's 32-bit libc.
static size_t count(uint64_t n) { if(n > SIZE_MAX) abort(); return (size_t)n; }
void *ac_realloc(void *p,uint64_t n){return realloc(p,count(n));}
int ac_memcmp(void *a,void *b,uint64_t n){return memcmp(a,b,count(n));}
uint64_t ac_fread(void *d,uint64_t n,uint64_t m,FILE *fp){return fread(d,count(n),count(m),fp);}
uint64_t ac_fwrite(void *d,uint64_t n,uint64_t m,FILE *fp){return fwrite(d,count(n),count(m),fp);}
int ac_fseek(FILE *fp,int64_t off,int where){return fseeko(fp,off,where);}
int64_t ac_ftell(FILE *fp){return ftello(fp);}
int ac_snprintf(char *d,uint64_t n,const char *format,...){
 va_list args;va_start(args,format);
 int result=vsnprintf(d,count(n),format,args);
 va_end(args);return result;
}
#include <unistd.h>
int64_t ac_write(int fd,const void *s,uint64_t n){return write(fd,s,count(n));}
int64_t ac_read(int fd,void *d,uint64_t n){return read(fd,d,count(n));}
#include <sys/stat.h>
// The in-memory host mounts a single rooted tree of regular files, no links.
char *ac_realpath(const char *path,char *dest){
 if(dest||!path||path[0]!='/')return NULL;
 size_t n=strlen(path);if(!n||n>8192)return NULL;
 char *copy=malloc(n+1);if(!copy)return NULL;
 size_t j=0;
 while(*path){
  while(*path=='/')path++;
  size_t len=strcspn(path,"/");
  if((len==1&&*path=='.')||(len==2&&!memcmp(path,"..",2))) {free(copy);return NULL;}
  if(len){copy[j++]='/';memcpy(copy+j,path,len);j+=len;}
  path+=len;
 }
 if(!j)copy[j++]='/';
 copy[j]=0;
 struct stat st;
 if(stat(copy,&st)||(!S_ISREG(st.st_mode)&&!S_ISDIR(st.st_mode))){free(copy);return NULL;}
 return copy;
}
