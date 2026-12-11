/* Root-owner-only, fixed offline worker. No root Python, provider or mutation. */
#include <sys/types.h>
#include <sys/stat.h>
#include <sys/acl.h>
#include <sys/sysctl.h>
#include <CommonCrypto/CommonDigest.h>
#include <errno.h>
#include <fcntl.h>
#include <fts.h>
#include <grp.h>
#include <limits.h>
#include <libproc.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define STATE "/private/var/db/dutchbay/camp-mqm"
#define RELEASE STATE "/sealed-offline-v1"
#define RUNTIME "/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9"
#define PYTHON RUNTIME "/bin/python3.9"
#define LAUNCHER RELEASE "/sealed-offline-launcher"
#define WORKER RELEASE "/camp_mqm_sealed_probe.py"
#define WORKER_SHA "ea6194c0faad333267fa0c4c5426c0864eab5674a2b191f67aefb3d354b9b800"
#define OS_BUILD "26B131"
#define NODES 2006
enum node_kind { NODE_FILE, NODE_DIR, NODE_LINK };
struct runtime_node { const char *name,*value; off_t size; mode_t mode; gid_t gid; enum node_kind kind; };
#include "runtime_inventory.h"
_Static_assert(sizeof(nodes)/sizeof(nodes[0]) == NODES, "inventory count");
static void refuse(const char *reason) { fprintf(stderr,"REFUSED: %s\n",reason); exit(1); }
static int hex64(const char *s) {
    return strlen(s)==64 && strspn(s,"0123456789abcdef")==64;
}
static int absent_acl(const char *path) {
    errno=0;
    acl_t a=acl_get_link_np(path,ACL_TYPE_EXTENDED);
    int saved=errno;
    if(a) { acl_free(a); return 0; }
    return saved==ENOENT;
}
static int root_node(const char *path,struct stat *s) {
    return lstat(path,s)==0 && s->st_uid==0 && !(s->st_mode&022) && absent_acl(path);
}
static void parent_chain(const char *path) {
    char copy[PATH_MAX];
    if(path[0]!='/' || strlen(path)>=sizeof(copy)) refuse("noncanonical path");
    strcpy(copy,path);
    struct stat st;
    if(!root_node("/",&st)||!S_ISDIR(st.st_mode)) refuse("root custody");
    for(char *p=copy+1; *p; ++p) {
        if(*p!='/') continue;
        *p='\0';
        if(!root_node(copy,&st)||!S_ISDIR(st.st_mode)) refuse("directory custody");
        *p='/';
    }
}
static int same(const struct stat *a,const struct stat *b) {
    return a->st_dev==b->st_dev && a->st_ino==b->st_ino && a->st_size==b->st_size
      && a->st_mode==b->st_mode && a->st_uid==b->st_uid && a->st_gid==b->st_gid
      && a->st_nlink==b->st_nlink
      && a->st_mtimespec.tv_sec==b->st_mtimespec.tv_sec && a->st_mtimespec.tv_nsec==b->st_mtimespec.tv_nsec
      && a->st_ctimespec.tv_sec==b->st_ctimespec.tv_sec && a->st_ctimespec.tv_nsec==b->st_ctimespec.tv_nsec;
}
static int pinned_file(const char *path,const struct stat *expected,const char *digest) {
    unsigned char buf[65536],hash[CC_SHA256_DIGEST_LENGTH];
    char out[65];
    CC_SHA256_CTX ctx;
    struct stat before,after,current;
    int fd=open(path,O_RDONLY|O_NOFOLLOW|O_NONBLOCK|O_CLOEXEC);
    if(fd<0) return 0;
    int ok=0;
    if(fstat(fd,&before)!=0||!S_ISREG(before.st_mode)||before.st_nlink!=1||!same(expected,&before)
       ||before.st_size<0||before.st_size>100000000) goto done;
    if(!CC_SHA256_Init(&ctx)) goto done;
    off_t total=0;
    for(;;) {
        ssize_t n=read(fd,buf,sizeof(buf));
        if(n<0) { if(errno==EINTR) continue; goto done; }
        if(n==0) break;
        total+=n;
        if(total>before.st_size||!CC_SHA256_Update(&ctx,buf,(CC_LONG)n)) goto done;
    }
    if(total!=before.st_size||fstat(fd,&after)!=0||lstat(path,&current)!=0||!same(&before,&after)||!same(&before,&current)) goto done;
    if(!CC_SHA256_Final(hash,&ctx)) goto done;
    for(unsigned i=0;i<sizeof(hash);i++) snprintf(out+2*i,3,"%02x",hash[i]);
    ok=strcmp(out,digest)==0;
done:
    close(fd);return ok;
}
static int cmp(const void *key,const void *row) {
    return strcmp((const char*)key,((const struct runtime_node*)row)->name);
}
static void verify_runtime(void) {
    char build[64]; size_t len=sizeof(build);
    if(sysctlbyname("kern.osversion",build,&len,NULL,0)!=0||len==0||len>sizeof(build)||build[len-1]!=0||strcmp(build,OS_BUILD)) refuse("OS build changed");
    parent_chain(RUNTIME);
    char root[]=RUNTIME; char *paths[]={root,NULL};
    FTS *tree=fts_open(paths,FTS_PHYSICAL|FTS_NOCHDIR,NULL);
    if(!tree) refuse("runtime traversal");
    unsigned char seen[NODES]={0}; size_t count=0; FTSENT *entry;
    for(;;) {
        errno=0;entry=fts_read(tree);
        if(!entry) { if(errno) refuse("runtime walk error");break; }
        if(entry->fts_info==FTS_DP) continue;
        if(entry->fts_info!=FTS_D&&entry->fts_info!=FTS_F&&entry->fts_info!=FTS_SL) refuse("unexpected runtime object");
        const char *relative=entry->fts_level==0?".":entry->fts_path+strlen(root)+1;
        const struct runtime_node *n=bsearch(relative,nodes,NODES,sizeof(nodes[0]),cmp);
        if(!n||seen[n-nodes]++) refuse("runtime inventory drift");
        struct stat st;
        if(!root_node(entry->fts_path,&st)||st.st_gid!=n->gid||(st.st_mode&07777)!=n->mode) refuse("runtime custody drift");
        if(n->kind==NODE_DIR) {
            if(!S_ISDIR(st.st_mode)||entry->fts_info!=FTS_D) refuse("runtime directory drift");
        } else if(n->kind==NODE_LINK) {
            char target[PATH_MAX];
            ssize_t z=readlink(entry->fts_path,target,sizeof(target)-1);
            if(!S_ISLNK(st.st_mode)||z<0||z!=n->size||z>=(ssize_t)sizeof(target)) refuse("runtime link drift");
            target[z]='\0';if(strcmp(target,n->value)) refuse("runtime target drift");
        } else if(!S_ISREG(st.st_mode)||st.st_size!=n->size||!pinned_file(entry->fts_path,&st,n->value)) refuse("runtime bytes drift");
        ++count;
    }
    if(fts_close(tree)!=0||count!=NODES) refuse("runtime census incomplete");
}
static void close_extra_fds(void) {
    struct proc_fdinfo rows[4096];
    int bytes=proc_pidinfo(getpid(),PROC_PIDLISTFDS,0,rows,sizeof(rows));
    if(bytes<=0||bytes>=(int)sizeof(rows)||bytes%(int)sizeof(rows[0])) refuse("descriptor census");
    for(int i=0;i<bytes/(int)sizeof(rows[0]);i++)
        if(rows[i].proc_fd>=3 && close(rows[i].proc_fd)!=0 && errno!=EBADF) refuse("close descriptor");
    bytes=proc_pidinfo(getpid(),PROC_PIDLISTFDS,0,rows,sizeof(rows));
    if(bytes<=0||bytes>=(int)sizeof(rows)||bytes%(int)sizeof(rows[0])) refuse("descriptor recensus");
    for(int i=0;i<bytes/(int)sizeof(rows[0]);i++)
        if(rows[i].proc_fd>=3) refuse("extra descriptor");
}
static void verify_installed_launcher(void) {
    char path[PROC_PIDPATHINFO_MAXSIZE];
    struct stat st;
    int n=proc_pidpath(getpid(),path,sizeof(path));
    if(n<=0||n>=(int)sizeof(path)||strcmp(path,LAUNCHER)) refuse("not the installed launcher");
    parent_chain(LAUNCHER);
    if(!root_node(LAUNCHER,&st)||!S_ISREG(st.st_mode)||st.st_gid!=0
       ||(st.st_mode&07777)!=0700||st.st_nlink!=1) refuse("launcher custody");
}
static void verify_worker(void) {
    struct stat st;
    parent_chain(WORKER);
    if(!root_node(WORKER,&st)||!S_ISREG(st.st_mode)||st.st_gid!=0
       ||(st.st_mode&07777)!=0444||st.st_size>32000||!pinned_file(WORKER,&st,WORKER_SHA))
       refuse("installed worker custody/hash");
}
int main(int argc,char **argv) {
    if(argc==2&&!strcmp(argv[1],"--verify-runtime")) {verify_runtime();puts("PINNED_RUNTIME_PASS");return 0;}
    if(getuid()!=0||geteuid()!=0||getgid()!=0||getegid()!=0) refuse("root owner required");
    verify_installed_launcher();
    if(argc==2&&!strcmp(argv[1],"--verify-installed")) {verify_runtime();verify_worker();puts("SEALED_INSTALL_PREFLIGHT_PASS");return 0;}
    if(argc!=3||!hex64(argv[2])) refuse("expected fixed role and SHA256");
    const char *account=NULL; uid_t uid=0;
    if(!strcmp(argv[1],"domain")) {account="campmqmdomain";uid=600;}
    else if(!strcmp(argv[1],"assurance")) {account="campmqmassurance";uid=601;}
    else if(!strcmp(argv[1],"execution")) {account="campmqmexec";uid=602;}
    else refuse("unknown role");
    verify_runtime();verify_worker();
    char home[PATH_MAX],packet[PATH_MAX],envhome[PATH_MAX+5],user[64],logname[64];
    if(snprintf(home,sizeof(home),STATE "/%s",account)>=(int)sizeof(home)) refuse("home length");
    if(snprintf(packet,sizeof(packet),"%s/input/offline-probe.json",home)>=(int)sizeof(packet)) refuse("packet length");
    parent_chain(packet);
    struct stat st;
    if(!root_node(packet,&st)||!S_ISREG(st.st_mode)||st.st_gid!=uid||st.st_nlink!=1
       ||(st.st_mode&07777)!=0440||st.st_size<=0||st.st_size>1000000) refuse("packet custody");
    snprintf(envhome,sizeof(envhome),"HOME=%s",home);
    snprintf(user,sizeof(user),"USER=%s",account);
    snprintf(logname,sizeof(logname),"LOGNAME=%s",account);
    char *env[]={"PATH=/usr/bin:/bin",envhome,user,logname,"LANG=C","LC_ALL=C",NULL};
    char *args[]={PYTHON,"-I","-S","-B",WORKER,argv[2],NULL};
    if(chdir("/")!=0) refuse("working directory");
    umask(077);
    int nullfd=open("/dev/null",O_RDONLY|O_CLOEXEC);
    if(nullfd<0||dup2(nullfd,STDIN_FILENO)<0) refuse("stdin");
    if(nullfd!=STDIN_FILENO)close(nullfd);
    close_extra_fds();
    gid_t group=(gid_t)uid;
    if(setgroups(1,&group)!=0||setgid(group)!=0||setuid(uid)!=0) refuse("privilege drop");
    if(getuid()!=uid||geteuid()!=uid||getgid()!=group||getegid()!=group) refuse("identity mismatch");
    gid_t actual[128];int n=getgroups(128,actual);
    if(!(n==0||(n==1&&actual[0]==group))) refuse("supplementary groups");
    if(setuid(0)==0) refuse("root identity regained");
    execve(PYTHON,args,env);
    refuse("worker exec failed");
    return 1;
}
