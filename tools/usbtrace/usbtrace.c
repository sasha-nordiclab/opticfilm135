// usbtrace: log every USB transfer a macOS program makes through IOUSBLib.
//
// Built as an x86_64 dylib and loaded into Plustek's QuickScan Plus with
// DYLD_INSERT_LIBRARIES (see README.md next to this file). It interposes
// IOCreatePlugInInterfaceForService and replaces the function tables of the
// IOUSBDeviceInterface / IOUSBInterfaceInterface objects the program gets with
// copies whose transfer functions log and then call the originals. It changes
// nothing the program sends or receives.
//
// Output: text log at $OPTISCAN_TRACE (old name OF135_TRACE also read), bulk payloads in <log>.bulk.
//   t=<s> CTL OUT|IN rt= rq= val= idx= len= ret= data=<hex>
//   t=<s> BULK OUT|IN pipe= len= ret= off=<offset in .bulk, or - if not kept>
//   t=<s> ASYNC OUT|IN pipe= len=

#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOCFPlugIn.h>
#include <IOKit/IOKitLib.h>
#include <IOKit/usb/IOUSBLib.h>
#include <mach/mach_time.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

// Image data after this many bytes is not stored. 64 MB unless the environment
// has OPTISCAN_TRACE_KEEP_MB (old name OF135_TRACE_KEEP_MB also read) (a full 3600 dpi pass is 1.1 GB: use 2048).
#define BULK_IN_KEEP_DEFAULT_MB 64u

static uint64_t bulk_in_keep_limit(void) {
    static uint64_t limit;
    if (!limit) {
        const char *e = getenv("OPTISCAN_TRACE_KEEP_MB");
        if (!e || !*e) e = getenv("OF135_TRACE_KEEP_MB");
        unsigned long mb = e ? strtoul(e, NULL, 10) : 0;
        limit = (uint64_t)(mb ? mb : BULK_IN_KEEP_DEFAULT_MB) * 1024u * 1024u;
    }
    return limit;
}

static FILE *g_log, *g_bulk;
static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
static uint64_t g_t0;
static mach_timebase_info_data_t g_tb;
static uint64_t g_bulk_off, g_bulk_in_kept;

static double now(void) {
    return (double)(mach_absolute_time() - g_t0) * g_tb.numer / g_tb.denom / 1e9;
}

static void hex(const void *p, size_t n) {
    const unsigned char *b = p;
    for (size_t i = 0; i < n; i++) fprintf(g_log, "%02x", b[i]);
}

static void log_ctl(const IOUSBDevRequest *r, IOReturn ret, UInt32 done) {
    if (!g_log) return;
    int in = r->bmRequestType & 0x80;
    size_t n = in ? done : r->wLength;
    pthread_mutex_lock(&g_lock);
    fprintf(g_log, "t=%.6f CTL %s rt=%02x rq=%02x val=%04x idx=%04x len=%u ret=%x data=",
            now(), in ? "IN" : "OUT", r->bmRequestType, r->bRequest, r->wValue, r->wIndex,
            r->wLength, ret);
    if (r->pData && n && (!in || ret == kIOReturnSuccess)) hex(r->pData, n);
    fputc('\n', g_log);
    fflush(g_log);
    pthread_mutex_unlock(&g_lock);
}

static void log_bulk(int in, UInt8 pipe, const void *buf, UInt32 len, IOReturn ret) {
    if (!g_log) return;
    pthread_mutex_lock(&g_lock);
    int keep = g_bulk && buf && len && ret == kIOReturnSuccess &&
               (!in || g_bulk_in_kept + len <= bulk_in_keep_limit());
    fprintf(g_log, "t=%.6f BULK %s pipe=%u len=%u ret=%x off=", now(), in ? "IN" : "OUT", pipe,
            len, ret);
    if (keep) {
        fprintf(g_log, "%llu\n", g_bulk_off);
        fwrite(buf, 1, len, g_bulk);
        fflush(g_bulk);
        g_bulk_off += len;
        if (in) g_bulk_in_kept += len;
    } else {
        fputs("-\n", g_log);
    }
    fflush(g_log);
    pthread_mutex_unlock(&g_lock);
}

static void log_note(const char *fmt, ...) {
    if (!g_log) return;
    va_list ap;
    va_start(ap, fmt);
    pthread_mutex_lock(&g_lock);
    fprintf(g_log, "t=%.6f ", now());
    vfprintf(g_log, fmt, ap);
    fputc('\n', g_log);
    fflush(g_log);
    pthread_mutex_unlock(&g_lock);
    va_end(ap);
}

// ---- device interface -------------------------------------------------------

static IOUSBDeviceInterface942 *g_dev_orig;
static IOUSBDeviceInterface942 g_dev_vt;

static IOReturn dev_DeviceRequest(void *self, IOUSBDevRequest *r) {
    IOReturn ret = g_dev_orig->DeviceRequest(self, r);
    log_ctl(r, ret, r->wLenDone);
    return ret;
}

static IOReturn dev_DeviceRequestTO(void *self, IOUSBDevRequestTO *r) {
    IOReturn ret = g_dev_orig->DeviceRequestTO(self, r);
    IOUSBDevRequest plain = {r->bmRequestType, r->bRequest, r->wValue, r->wIndex,
                             r->wLength, r->pData, r->wLenDone};
    log_ctl(&plain, ret, r->wLenDone);
    return ret;
}

// Calls that carry no data but change the device's state: logged as NOTE lines.
#define DEV_CALL0(name)                                         \
    static IOReturn dev_##name(void *self) {                    \
        IOReturn ret = g_dev_orig->name(self);                  \
        log_note("NOTE device " #name " ret=%x", ret);          \
        return ret;                                             \
    }
DEV_CALL0(USBDeviceOpen)
DEV_CALL0(USBDeviceOpenSeize)
DEV_CALL0(USBDeviceClose)
DEV_CALL0(ResetDevice)

static IOReturn dev_SetConfiguration(void *self, UInt8 config) {
    IOReturn ret = g_dev_orig->SetConfiguration(self, config);
    log_note("NOTE device SetConfiguration %u ret=%x", config, ret);
    return ret;
}

static IOReturn dev_GetConfiguration(void *self, UInt8 *config) {
    IOReturn ret = g_dev_orig->GetConfiguration(self, config);
    log_note("NOTE device GetConfiguration -> %u ret=%x", config ? *config : 0, ret);
    return ret;
}

static IOReturn dev_USBDeviceSuspend(void *self, Boolean suspend) {
    IOReturn ret = g_dev_orig->USBDeviceSuspend(self, suspend);
    log_note("NOTE device USBDeviceSuspend %u ret=%x", suspend, ret);
    return ret;
}

static IOReturn dev_USBDeviceReEnumerate(void *self, UInt32 options) {
    IOReturn ret = g_dev_orig->USBDeviceReEnumerate(self, options);
    log_note("NOTE device USBDeviceReEnumerate %x ret=%x", (unsigned)options, ret);
    return ret;
}

// ---- interface interface ----------------------------------------------------

static IOUSBInterfaceInterface942 *g_if_orig;
static IOUSBInterfaceInterface942 g_if_vt;

static IOReturn if_ControlRequest(void *self, UInt8 pipe, IOUSBDevRequest *r) {
    IOReturn ret = g_if_orig->ControlRequest(self, pipe, r);
    log_ctl(r, ret, r->wLenDone);
    return ret;
}

static IOReturn if_ControlRequestTO(void *self, UInt8 pipe, IOUSBDevRequestTO *r) {
    IOReturn ret = g_if_orig->ControlRequestTO(self, pipe, r);
    IOUSBDevRequest plain = {r->bmRequestType, r->bRequest, r->wValue, r->wIndex,
                             r->wLength, r->pData, r->wLenDone};
    log_ctl(&plain, ret, r->wLenDone);
    return ret;
}

static IOReturn if_ReadPipe(void *self, UInt8 pipe, void *buf, UInt32 *size) {
    IOReturn ret = g_if_orig->ReadPipe(self, pipe, buf, size);
    log_bulk(1, pipe, buf, size ? *size : 0, ret);
    return ret;
}

static IOReturn if_WritePipe(void *self, UInt8 pipe, void *buf, UInt32 size) {
    IOReturn ret = g_if_orig->WritePipe(self, pipe, buf, size);
    log_bulk(0, pipe, buf, size, ret);
    return ret;
}

static IOReturn if_ReadPipeTO(void *self, UInt8 pipe, void *buf, UInt32 *size, UInt32 ndt,
                              UInt32 ct) {
    IOReturn ret = g_if_orig->ReadPipeTO(self, pipe, buf, size, ndt, ct);
    log_bulk(1, pipe, buf, size ? *size : 0, ret);
    return ret;
}

static IOReturn if_WritePipeTO(void *self, UInt8 pipe, void *buf, UInt32 size, UInt32 ndt,
                               UInt32 ct) {
    IOReturn ret = g_if_orig->WritePipeTO(self, pipe, buf, size, ndt, ct);
    log_bulk(0, pipe, buf, size, ret);
    return ret;
}

static IOReturn if_ReadPipeAsync(void *self, UInt8 pipe, void *buf, UInt32 size,
                                 IOAsyncCallback1 cb, void *refcon) {
    log_note("ASYNC IN pipe=%u len=%u", pipe, size);
    return g_if_orig->ReadPipeAsync(self, pipe, buf, size, cb, refcon);
}

static IOReturn if_WritePipeAsync(void *self, UInt8 pipe, void *buf, UInt32 size,
                                  IOAsyncCallback1 cb, void *refcon) {
    log_note("ASYNC OUT pipe=%u len=%u", pipe, size);
    return g_if_orig->WritePipeAsync(self, pipe, buf, size, cb, refcon);
}

static IOReturn if_ReadPipeAsyncTO(void *self, UInt8 pipe, void *buf, UInt32 size, UInt32 ndt,
                                   UInt32 ct, IOAsyncCallback1 cb, void *refcon) {
    log_note("ASYNC IN pipe=%u len=%u", pipe, size);
    return g_if_orig->ReadPipeAsyncTO(self, pipe, buf, size, ndt, ct, cb, refcon);
}

// ---- plug-in objects: catch QueryInterface ----------------------------------

#define IF_CALL0(name)                                          \
    static IOReturn if_##name(void *self) {                     \
        IOReturn ret = g_if_orig->name(self);                   \
        log_note("NOTE interface " #name " ret=%x", ret);       \
        return ret;                                             \
    }
#define IF_CALL1(name)                                          \
    static IOReturn if_##name(void *self, UInt8 arg) {          \
        IOReturn ret = g_if_orig->name(self, arg);              \
        log_note("NOTE interface " #name " %u ret=%x", arg, ret); \
        return ret;                                             \
    }
IF_CALL0(USBInterfaceOpen)
IF_CALL0(USBInterfaceOpenSeize)
IF_CALL0(USBInterfaceClose)
IF_CALL1(SetAlternateInterface)
IF_CALL1(AbortPipe)
IF_CALL1(ResetPipe)
IF_CALL1(ClearPipeStall)
IF_CALL1(ClearPipeStallBothEnds)

enum { KIND_DEVICE, KIND_INTERFACE };
static IOCFPlugInInterface *g_plug_orig[2];
static IOCFPlugInInterface g_plug_vt[2];

static void wrap_usb_object(int kind, void *obj) {
    void **slot = obj;  // first word of the object is its function table pointer
    if (kind == KIND_DEVICE) {
        if (*slot == &g_dev_vt) return;
        if (!g_dev_orig) {
            g_dev_orig = *slot;
            memcpy(&g_dev_vt, g_dev_orig, sizeof g_dev_vt);
            g_dev_vt.DeviceRequest = dev_DeviceRequest;
            g_dev_vt.DeviceRequestTO = dev_DeviceRequestTO;
            g_dev_vt.USBDeviceOpen = dev_USBDeviceOpen;
            g_dev_vt.USBDeviceOpenSeize = dev_USBDeviceOpenSeize;
            g_dev_vt.USBDeviceClose = dev_USBDeviceClose;
            g_dev_vt.ResetDevice = dev_ResetDevice;
            g_dev_vt.SetConfiguration = dev_SetConfiguration;
            g_dev_vt.GetConfiguration = dev_GetConfiguration;
            g_dev_vt.USBDeviceSuspend = dev_USBDeviceSuspend;
            g_dev_vt.USBDeviceReEnumerate = dev_USBDeviceReEnumerate;
        }
        if (*slot != g_dev_orig) { log_note("NOTE unexpected device table, not wrapped"); return; }
        *slot = &g_dev_vt;
        log_note("NOTE device interface wrapped");
    } else {
        if (*slot == &g_if_vt) return;
        if (!g_if_orig) {
            g_if_orig = *slot;
            memcpy(&g_if_vt, g_if_orig, sizeof g_if_vt);
            g_if_vt.ControlRequest = if_ControlRequest;
            g_if_vt.ControlRequestTO = if_ControlRequestTO;
            g_if_vt.ReadPipe = if_ReadPipe;
            g_if_vt.WritePipe = if_WritePipe;
            g_if_vt.ReadPipeTO = if_ReadPipeTO;
            g_if_vt.WritePipeTO = if_WritePipeTO;
            g_if_vt.ReadPipeAsync = if_ReadPipeAsync;
            g_if_vt.WritePipeAsync = if_WritePipeAsync;
            g_if_vt.ReadPipeAsyncTO = if_ReadPipeAsyncTO;
            g_if_vt.USBInterfaceOpen = if_USBInterfaceOpen;
            g_if_vt.USBInterfaceOpenSeize = if_USBInterfaceOpenSeize;
            g_if_vt.USBInterfaceClose = if_USBInterfaceClose;
            g_if_vt.SetAlternateInterface = if_SetAlternateInterface;
            g_if_vt.AbortPipe = if_AbortPipe;
            g_if_vt.ResetPipe = if_ResetPipe;
            g_if_vt.ClearPipeStall = if_ClearPipeStall;
            g_if_vt.ClearPipeStallBothEnds = if_ClearPipeStallBothEnds;
        }
        if (*slot != g_if_orig) { log_note("NOTE unexpected interface table, not wrapped"); return; }
        *slot = &g_if_vt;
        log_note("NOTE interface interface wrapped");
    }
}

static HRESULT plug_qi(int kind, void *self, REFIID iid, LPVOID *ppv) {
    HRESULT r = g_plug_orig[kind]->QueryInterface(self, iid, ppv);
    if (r == S_OK && ppv && *ppv && *ppv != self) wrap_usb_object(kind, *ppv);
    return r;
}
static HRESULT plug_qi_dev(void *self, REFIID iid, LPVOID *ppv) { return plug_qi(KIND_DEVICE, self, iid, ppv); }
static HRESULT plug_qi_if(void *self, REFIID iid, LPVOID *ppv) { return plug_qi(KIND_INTERFACE, self, iid, ppv); }

static kern_return_t my_IOCreatePlugInInterfaceForService(io_service_t service,
                                                          CFUUIDRef pluginType,
                                                          CFUUIDRef interfaceType,
                                                          IOCFPlugInInterface ***out,
                                                          SInt32 *score) {
    kern_return_t kr = IOCreatePlugInInterfaceForService(service, pluginType, interfaceType, out, score);
    if (kr != KERN_SUCCESS || !out || !*out || !g_log) return kr;
    int kind;
    if (CFEqual(pluginType, kIOUSBDeviceUserClientTypeID)) kind = KIND_DEVICE;
    else if (CFEqual(pluginType, kIOUSBInterfaceUserClientTypeID)) kind = KIND_INTERFACE;
    else return kr;

    pthread_mutex_lock(&g_lock);
    void **slot = (void **)*out;
    if (*slot != &g_plug_vt[kind]) {
        if (!g_plug_orig[kind]) {
            g_plug_orig[kind] = *slot;
            memcpy(&g_plug_vt[kind], g_plug_orig[kind], sizeof g_plug_vt[kind]);
            g_plug_vt[kind].QueryInterface = kind == KIND_DEVICE ? plug_qi_dev : plug_qi_if;
        }
        if (*slot == g_plug_orig[kind]) *slot = &g_plug_vt[kind];
    }
    pthread_mutex_unlock(&g_lock);
    log_note("NOTE plug-in created kind=%s", kind == KIND_DEVICE ? "device" : "interface");
    return kr;
}

__attribute__((used)) static struct {
    const void *replacement, *replacee;
} interposers[] __attribute__((section("__DATA,__interpose"))) = {
    {(const void *)my_IOCreatePlugInInterfaceForService, (const void *)IOCreatePlugInInterfaceForService},
};

__attribute__((constructor)) static void init(void) {
    const char *path = getenv("OPTISCAN_TRACE");
    if (!path || !*path) path = getenv("OF135_TRACE");
    if (!path || !*path) return;
    char bulk[1024];
    snprintf(bulk, sizeof bulk, "%s.bulk", path);
    g_log = fopen(path, "w");
    g_bulk = fopen(bulk, "wb");
    mach_timebase_info(&g_tb);
    g_t0 = mach_absolute_time();
    log_note("NOTE usbtrace loaded pid=%d", getpid());
}
