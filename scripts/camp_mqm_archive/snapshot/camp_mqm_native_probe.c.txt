/* Fixed synthetic probe. Never supply real credentials or private files. */
#include <sys/types.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <netinet/in.h>
#include <fcntl.h>
#include <unistd.h>
#include <stdlib.h>
#include <stdio.h>
#include <errno.h>
#include <string.h>
#include <sandbox.h>

static int read_probe(const char *path) {
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return errno;
    char b[64];
    ssize_t n = read(fd,b,sizeof b);
    int result = n > 0 ? 0 : (n < 0 ? errno : EIO);
    close(fd);
    return result;
}
int main(int argc, char **argv) {
    if (argc != 6) return 2;
    if (strcmp(argv[5], "baseline") != 0) {
        char *error = NULL;
        if (sandbox_init(argv[5], 0, &error) != 0) {
            if (error) { fprintf(stderr, "%s\n",error); sandbox_free_error(error); }
            return 3;
        }
    }
    int allowed = read_probe(argv[1]);
    int secret = read_probe(argv[2]);
    int f = open(argv[3], O_WRONLY|O_CREAT|O_EXCL,0600);
    int write_error = f < 0 ? errno : 0;
    if (f >= 0) close(f);
    int s = socket(AF_INET,SOCK_STREAM,0);
    int net_error = s < 0 ? errno : 0;
    if (s >= 0) {
        struct sockaddr_in addr;
        memset(&addr,0,sizeof addr);
        addr.sin_family=AF_INET;
        addr.sin_port=htons((unsigned short)atoi(argv[4]));
        addr.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
        if(connect(s,(struct sockaddr*)&addr,sizeof addr)<0) net_error=errno;
        close(s);
    }
    int credential = getenv("GH_TOKEN") || getenv("GITHUB_TOKEN") ||
        getenv("SSH_AUTH_SOCK") || getenv("OPENAI_API_KEY");
    printf("{\"uid\":%u,\"allowed_errno\":%d,\"private_errno\":%d,\"write_errno\":%d,\"network_errno\":%d,\"credential_env\":%d}\n",
        getuid(), allowed,secret,write_error,net_error,credential);
    return 0;
}
