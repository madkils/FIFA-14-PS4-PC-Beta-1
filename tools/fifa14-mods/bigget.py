import sys, struct, zlib
def entries(path):
    with open(path,'rb') as f:
        head=f.read(16); count,header=struct.unpack('>II',head[8:16]); d=f.read(header)
    out,p={},0
    for _ in range(count):
        off,size=struct.unpack_from('>II',d,p); e=d.index(b'\0',p+8); out[d[p+8:e].decode('latin1')]=(off,size); p=e+1
    return out
def unchunk(data):
    if data[:8]!=b'chunkzip': return data
    _v,usize,_b,nseg,align=struct.unpack_from('>5I',data,8); out=bytearray(); p=28
    for _ in range(nseg):
        p+=(-(p+8))%align; size,kind=struct.unpack_from('>II',data,p); c=data[p+8:p+8+size]
        out+=zlib.decompress(c,-15) if kind==1 else c; p+=8+size
    return bytes(out)
if __name__=='__main__':
    big,name,dst=sys.argv[1:4]; off,size=entries(big)[name]
    with open(big,'rb') as f: f.seek(off); data=f.read(size)
    open(dst,'wb').write(unchunk(data)); print(name,size,'->',len(unchunk(data)))
