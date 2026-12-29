import sys, struct, glob, os
for path in sys.argv[1:]:
    with open(path,'rb') as f:
        head=f.read(16)
        if head[:4]!=b'BIG4': continue
        count,header=struct.unpack('>II',head[8:16]); d=f.read(header)
    p=0
    for _ in range(count):
        off,size=struct.unpack_from('>II',d,p); e=d.index(b'\0',p+8)
        print(os.path.basename(path), d[p+8:e].decode('latin1'), size); p=e+1
