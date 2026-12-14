/*
 * rvrdp - a small wrapper around the FreeRDP 3 client library so Nexus can show an
 * RDP session inside a Qt tab on macOS and Linux. Python loads it with ctypes (see
 * rdp_native.py).
 *
 * FreeRDP decodes the session into an in-memory framebuffer (its GDI backend). After each
 * paint batch the changed rectangle is copied into a separate "front" buffer that the UI
 * thread reads under a mutex, so Qt never touches FreeRDP's own buffers.
 *
 * Threads: rv_run() blocks on a Python worker thread and runs the RDP event loop; every
 * callback in rv_callbacks is called from that thread. Input functions may be called from
 * the UI thread. Clipboard and resize requests are queued and handled on the RDP thread.
 *
 * Build: see build_native.sh (macOS: `brew install freerdp`; Linux: the FreeRDP 3 client
 * development package, e.g. freerdp3-dev / freerdp-devel).
 */
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <freerdp/freerdp.h>
#include <freerdp/client.h>
#include <freerdp/client/channels.h>
#include <freerdp/client/cliprdr.h>
#include <freerdp/client/cmdline.h>
#include <freerdp/client/disp.h>
#include <freerdp/channels/channels.h>
#include <freerdp/codec/color.h>
#include <freerdp/constants.h>
#include <freerdp/crypto/certificate.h>
#include <freerdp/event.h>
#include <freerdp/gdi/gdi.h>
#include <freerdp/gdi/gfx.h>
#include <freerdp/graphics.h>
#include <freerdp/locale/keyboard.h>
#include <freerdp/utils/helpers.h>
#include <freerdp/version.h>
#include <winpr/input.h>
#include <winpr/string.h>
#include <winpr/synch.h>
#include <winpr/sysinfo.h>
#include <winpr/user.h>

#define RV_EXPORT __attribute__((visibility("default")))

enum
{
	RV_STATE_CONNECTING = 1,
	RV_STATE_CONNECTED = 2,    /* graphics ready, desktop is being drawn */
	RV_STATE_RECONNECTING = 3, /* connection dropped, FreeRDP is trying to restore it */
};

#define RV_MAX_RECONNECTS 3 /* within RV_RECONNECT_WINDOW_MS, then give up */
#define RV_RECONNECT_WINDOW_MS 60000

enum
{
	RV_CURSOR_IMAGE = 0,
	RV_CURSOR_HIDDEN = 1,
	RV_CURSOR_DEFAULT = 2,
};

enum
{
	RV_FLAG_CLIPBOARD = 1,
	RV_FLAG_ADMIN = 2,
	RV_FLAG_DRIVE = 4,
	RV_FLAG_AUDIO = 8,
	RV_FLAG_LEGACY_SECURITY = 16, /* also allow standard RDP security (very old servers only) */
};

typedef struct
{
	void (*on_paint)(int x, int y, int w, int h);
	void (*on_resize)(int w, int h);
	void (*on_state)(int state);
	/* return 1 = accept and remember, 2 = accept this time, 0 = reject.
	   flags: RV_CERT_CHANGED, RV_CERT_MISMATCH. fingerprint is always a SHA-256 fingerprint. */
	unsigned (*on_verify_cert)(const char* host, int port, const char* common_name,
	                           const char* subject, const char* issuer, const char* fingerprint,
	                           int flags);
	/* bgra is width*height*4 bytes, only valid during the call */
	void (*on_cursor)(int kind, int w, int h, int hot_x, int hot_y, const unsigned char* bgra);
	void (*on_clipboard)(const char* utf8);
	void (*on_log)(const char* msg);
} rv_callbacks;

typedef struct rv_session rv_session;

typedef struct
{
	rdpClientContext common; /* must be first */
	rv_session* rv;
} rvContext;

typedef struct
{
	rdpPointer pointer; /* must be first */
	BYTE* pixels;
} rvPointer;

struct rv_session
{
	rdpContext* context;
	rv_callbacks cb;
	HANDLE wake; /* wakes the RDP thread to handle queued work */
	volatile BOOL active;
	volatile BOOL stopping; /* rv_stop() was called */
	BOOL ever_active; /* PostConnect succeeded at least once */
	int reconnects;
	UINT64 first_reconnect_ms;

	pthread_mutex_t lock; /* guards everything below */
	BYTE* front;
	int fw, fh;
	BOOL want_resize;
	UINT32 rw, rh, r_desktop_scale, r_device_scale;
	BOOL want_clip_announce;
	char* local_clip; /* local clipboard text offered to the server (UTF-8, CRLF) */

	/* channel callbacks can run on FreeRDP's channel threads, so these are under the lock too */
	DispClientContext* disp;
	BOOL disp_ready;
	CliprdrClientContext* clip;
	BOOL clip_ready;
};

#define RV_CERT_CHANGED 1  /* differs from the certificate accepted before */
#define RV_CERT_MISMATCH 2 /* issued to a different name than the host connected to */

/* Free text that may hold something secret (clipboard contents), wiping it first. */
static void rv_free_secret(char* p)
{
	if (p)
	{
		volatile char* v = p;
		while (*v)
			*v++ = 0;
		free(p);
	}
}

#define RV(ctx) (((rvContext*)(ctx))->rv)

static void rv_log(rv_session* rv, const char* msg)
{
	if (rv && rv->cb.on_log)
		rv->cb.on_log(msg);
}

/* ------------------------------------------------------------------ front buffer */
static BOOL rv_front_resize(rv_session* rv, int w, int h)
{
	BOOL changed = FALSE;
	pthread_mutex_lock(&rv->lock);
	if (w != rv->fw || h != rv->fh || !rv->front)
	{
		BYTE* buf = calloc((size_t)w * (size_t)h, 4);
		if (buf)
		{
			free(rv->front);
			rv->front = buf;
			rv->fw = w;
			rv->fh = h;
			changed = TRUE;
		}
	}
	pthread_mutex_unlock(&rv->lock);
	if (changed && rv->cb.on_resize)
		rv->cb.on_resize(w, h);
	return changed;
}

static BOOL rv_begin_paint(rdpContext* context)
{
	rdpGdi* gdi = context->gdi;
	if (gdi && gdi->primary && gdi->primary->hdc && gdi->primary->hdc->hwnd)
		gdi->primary->hdc->hwnd->invalid->null = TRUE;
	return TRUE;
}

static BOOL rv_end_paint(rdpContext* context)
{
	rv_session* rv = RV(context);
	rdpGdi* gdi = context->gdi;
	if (!gdi || !gdi->primary || !gdi->primary->hdc || !gdi->primary->hdc->hwnd)
		return TRUE;
	HGDI_WND hwnd = gdi->primary->hdc->hwnd;
	if (hwnd->invalid->null)
		return TRUE;

	INT32 x = hwnd->invalid->x, y = hwnd->invalid->y;
	INT32 w = hwnd->invalid->w, h = hwnd->invalid->h;
	hwnd->invalid->null = TRUE;
	hwnd->ninvalid = 0;

	if (gdi->width != rv->fw || gdi->height != rv->fh)
	{
		rv_front_resize(rv, gdi->width, gdi->height);
		x = 0, y = 0, w = gdi->width, h = gdi->height;
	}

	pthread_mutex_lock(&rv->lock);
	if (x < 0) w += x, x = 0;
	if (y < 0) h += y, y = 0;
	if (x + w > rv->fw) w = rv->fw - x;
	if (y + h > rv->fh) h = rv->fh - y;
	if (w > 0 && h > 0 && rv->front)
	{
		const size_t dst_stride = (size_t)rv->fw * 4;
		for (INT32 row = 0; row < h; row++)
			memcpy(rv->front + (size_t)(y + row) * dst_stride + (size_t)x * 4,
			       gdi->primary_buffer + (size_t)(y + row) * gdi->stride + (size_t)x * 4,
			       (size_t)w * 4);
	}
	pthread_mutex_unlock(&rv->lock);

	if (w > 0 && h > 0 && rv->cb.on_paint)
		rv->cb.on_paint(x, y, w, h);
	return TRUE;
}

static BOOL rv_desktop_resize(rdpContext* context)
{
	rdpSettings* settings = context->settings;
	const UINT32 w = freerdp_settings_get_uint32(settings, FreeRDP_DesktopWidth);
	const UINT32 h = freerdp_settings_get_uint32(settings, FreeRDP_DesktopHeight);
	if (context->gdi && !gdi_resize(context->gdi, w, h))
		return FALSE;
	rv_front_resize(RV(context), (int)w, (int)h);
	return TRUE;
}

static BOOL rv_play_sound(rdpContext* context, const PLAY_SOUND_UPDATE* play_sound)
{
	WINPR_UNUSED(context);
	WINPR_UNUSED(play_sound);
	return TRUE;
}

/* ----------------------------------------------------------------------- cursor */
static BOOL rv_pointer_new(rdpContext* context, rdpPointer* pointer)
{
	rvPointer* p = (rvPointer*)pointer;
	const size_t size = (size_t)pointer->width * pointer->height * 4;
	p->pixels = size ? calloc(size, 1) : NULL;
	if (size && !p->pixels)
		return FALSE;
	if (size && !freerdp_image_copy_from_pointer_data(
	                p->pixels, PIXEL_FORMAT_BGRA32, 0, 0, 0, pointer->width, pointer->height,
	                pointer->xorMaskData, pointer->lengthXorMask, pointer->andMaskData,
	                pointer->lengthAndMask, pointer->xorBpp, &context->gdi->palette))
	{
		free(p->pixels);
		p->pixels = NULL;
		return FALSE;
	}
	return TRUE;
}

static void rv_pointer_free(rdpContext* context, rdpPointer* pointer)
{
	WINPR_UNUSED(context);
	rvPointer* p = (rvPointer*)pointer;
	free(p->pixels);
	p->pixels = NULL;
}

static BOOL rv_pointer_set(rdpContext* context, rdpPointer* pointer)
{
	rv_session* rv = RV(context);
	rvPointer* p = (rvPointer*)pointer;
	if (rv->cb.on_cursor && p->pixels)
		rv->cb.on_cursor(RV_CURSOR_IMAGE, (int)pointer->width, (int)pointer->height,
		                 (int)pointer->xPos, (int)pointer->yPos, p->pixels);
	return TRUE;
}

static BOOL rv_pointer_set_null(rdpContext* context)
{
	rv_session* rv = RV(context);
	if (rv->cb.on_cursor)
		rv->cb.on_cursor(RV_CURSOR_HIDDEN, 0, 0, 0, 0, NULL);
	return TRUE;
}

static BOOL rv_pointer_set_default(rdpContext* context)
{
	rv_session* rv = RV(context);
	if (rv->cb.on_cursor)
		rv->cb.on_cursor(RV_CURSOR_DEFAULT, 0, 0, 0, 0, NULL);
	return TRUE;
}

static BOOL rv_pointer_set_position(rdpContext* context, UINT32 x, UINT32 y)
{
	WINPR_UNUSED(context);
	WINPR_UNUSED(x);
	WINPR_UNUSED(y);
	return TRUE; /* never move the user's real mouse pointer */
}

/* -------------------------------------------------------------------- clipboard */
static UINT rv_clip_send_format_list(rv_session* rv)
{
	CLIPRDR_FORMAT format = { CF_UNICODETEXT, NULL };
	CLIPRDR_FORMAT_LIST list = { 0 };
	list.common.msgType = CB_FORMAT_LIST;
	pthread_mutex_lock(&rv->lock);
	list.numFormats = rv->local_clip ? 1 : 0;
	CliprdrClientContext* clip = rv->clip;
	pthread_mutex_unlock(&rv->lock);
	list.formats = &format;
	return clip ? clip->ClientFormatList(clip, &list) : CHANNEL_RC_OK;
}

static UINT rv_clip_server_caps(CliprdrClientContext* clip, const CLIPRDR_CAPABILITIES* caps)
{
	WINPR_UNUSED(clip);
	WINPR_UNUSED(caps);
	return CHANNEL_RC_OK;
}

static UINT rv_clip_monitor_ready(CliprdrClientContext* clip, const CLIPRDR_MONITOR_READY* ready)
{
	WINPR_UNUSED(ready);
	rv_session* rv = clip->custom;
	CLIPRDR_CAPABILITIES caps = { 0 };
	CLIPRDR_GENERAL_CAPABILITY_SET general = { 0 };
	caps.cCapabilitiesSets = 1;
	caps.capabilitySets = (CLIPRDR_CAPABILITY_SET*)&general;
	general.capabilitySetType = CB_CAPSTYPE_GENERAL;
	general.capabilitySetLength = 12;
	general.version = CB_CAPS_VERSION_2;
	general.generalFlags = CB_USE_LONG_FORMAT_NAMES;
	UINT rc = clip->ClientCapabilities(clip, &caps);
	if (rc != CHANNEL_RC_OK)
		return rc;
	pthread_mutex_lock(&rv->lock);
	rv->clip_ready = TRUE;
	pthread_mutex_unlock(&rv->lock);
	return rv_clip_send_format_list(rv);
}

static UINT rv_clip_server_format_list(CliprdrClientContext* clip, const CLIPRDR_FORMAT_LIST* list)
{
	CLIPRDR_FORMAT_LIST_RESPONSE resp = { 0 };
	resp.common.msgType = CB_FORMAT_LIST_RESPONSE;
	resp.common.msgFlags = CB_RESPONSE_OK;
	UINT rc = clip->ClientFormatListResponse(clip, &resp);
	if (rc != CHANNEL_RC_OK)
		return rc;
	for (UINT32 i = 0; i < list->numFormats; i++)
	{
		if (list->formats[i].formatId == CF_UNICODETEXT)
		{
			/* fetch text right away so it is on the Mac clipboard when the user pastes */
			CLIPRDR_FORMAT_DATA_REQUEST req = { 0 };
			req.common.msgType = CB_FORMAT_DATA_REQUEST;
			req.requestedFormatId = CF_UNICODETEXT;
			return clip->ClientFormatDataRequest(clip, &req);
		}
	}
	return CHANNEL_RC_OK;
}

static UINT rv_clip_server_format_list_response(CliprdrClientContext* clip,
                                                const CLIPRDR_FORMAT_LIST_RESPONSE* resp)
{
	WINPR_UNUSED(clip);
	WINPR_UNUSED(resp);
	return CHANNEL_RC_OK;
}

static UINT rv_clip_server_data_request(CliprdrClientContext* clip,
                                        const CLIPRDR_FORMAT_DATA_REQUEST* req)
{
	rv_session* rv = clip->custom;
	CLIPRDR_FORMAT_DATA_RESPONSE resp = { 0 };
	WCHAR* text = NULL;
	size_t len = 0;
	resp.common.msgType = CB_FORMAT_DATA_RESPONSE;

	pthread_mutex_lock(&rv->lock);
	if (req->requestedFormatId == CF_UNICODETEXT && rv->local_clip)
		text = ConvertUtf8ToWCharAlloc(rv->local_clip, &len);
	pthread_mutex_unlock(&rv->lock);

	if (text)
	{
		resp.common.msgFlags = CB_RESPONSE_OK;
		resp.common.dataLen = (UINT32)((len + 1) * sizeof(WCHAR));
		resp.requestedFormatData = (const BYTE*)text;
	}
	else
		resp.common.msgFlags = CB_RESPONSE_FAIL;
	UINT rc = clip->ClientFormatDataResponse(clip, &resp);
	if (text)
	{
		memset(text, 0, (len + 1) * sizeof(WCHAR));
		free(text);
	}
	return rc;
}

static UINT rv_clip_server_data_response(CliprdrClientContext* clip,
                                         const CLIPRDR_FORMAT_DATA_RESPONSE* resp)
{
	rv_session* rv = clip->custom;
	if ((resp->common.msgFlags & CB_RESPONSE_FAIL) || !resp->requestedFormatData)
		return CHANNEL_RC_OK;
	const size_t wlen = resp->common.dataLen / sizeof(WCHAR);
	char* text = ConvertWCharNToUtf8Alloc((const WCHAR*)resp->requestedFormatData, wlen, NULL);
	if (text)
	{
		if (rv->cb.on_clipboard)
			rv->cb.on_clipboard(text);
		rv_free_secret(text);
	}
	return CHANNEL_RC_OK;
}

/* ------------------------------------------------------------- display control */
static UINT rv_disp_caps(DispClientContext* disp, UINT32 max_monitors, UINT32 factor_a,
                         UINT32 factor_b)
{
	WINPR_UNUSED(max_monitors);
	WINPR_UNUSED(factor_a);
	WINPR_UNUSED(factor_b);
	rv_session* rv = disp->custom;
	pthread_mutex_lock(&rv->lock);
	rv->disp_ready = TRUE;
	pthread_mutex_unlock(&rv->lock);
	rv_log(rv, "display control ready (desktop follows the tab size)");
	SetEvent(rv->wake);
	return CHANNEL_RC_OK;
}

/* ---------------------------------------------------------------------- channels */
static void rv_channel_connected(void* context, const ChannelConnectedEventArgs* e)
{
	rv_session* rv = RV(context);
	if (strcmp(e->name, DISP_DVC_CHANNEL_NAME) == 0)
	{
		DispClientContext* disp = (DispClientContext*)e->pInterface;
		disp->custom = rv;
		disp->DisplayControlCaps = rv_disp_caps;
		pthread_mutex_lock(&rv->lock);
		rv->disp = disp;
		pthread_mutex_unlock(&rv->lock);
	}
	else if (strcmp(e->name, CLIPRDR_SVC_CHANNEL_NAME) == 0)
	{
		CliprdrClientContext* clip = (CliprdrClientContext*)e->pInterface;
		clip->custom = rv;
		clip->ServerCapabilities = rv_clip_server_caps;
		clip->MonitorReady = rv_clip_monitor_ready;
		clip->ServerFormatList = rv_clip_server_format_list;
		clip->ServerFormatListResponse = rv_clip_server_format_list_response;
		clip->ServerFormatDataRequest = rv_clip_server_data_request;
		clip->ServerFormatDataResponse = rv_clip_server_data_response;
		pthread_mutex_lock(&rv->lock);
		rv->clip = clip;
		pthread_mutex_unlock(&rv->lock);
	}
	else
		freerdp_client_OnChannelConnectedEventHandler(context, e);
}

static void rv_channel_disconnected(void* context, const ChannelDisconnectedEventArgs* e)
{
	rv_session* rv = RV(context);
	if (strcmp(e->name, DISP_DVC_CHANNEL_NAME) == 0)
	{
		pthread_mutex_lock(&rv->lock);
		rv->disp = NULL;
		rv->disp_ready = FALSE;
		pthread_mutex_unlock(&rv->lock);
	}
	else if (strcmp(e->name, CLIPRDR_SVC_CHANNEL_NAME) == 0)
	{
		pthread_mutex_lock(&rv->lock);
		rv->clip = NULL;
		rv->clip_ready = FALSE;
		pthread_mutex_unlock(&rv->lock);
	}
	else
		freerdp_client_OnChannelDisconnectedEventHandler(context, e);
}

/* -------------------------------------------------------------- instance callbacks */
static BOOL rv_pre_connect(freerdp* instance)
{
	rdpContext* context = instance->context;
	rdpSettings* settings = context->settings;
#ifdef __APPLE__
	const UINT32 os_major = OSMAJORTYPE_MACINTOSH, os_minor = OSMINORTYPE_MACINTOSH;
#else
	const UINT32 os_major = OSMAJORTYPE_UNIX, os_minor = OSMINORTYPE_NATIVE_XSERVER;
#endif
	if (!freerdp_settings_set_uint32(settings, FreeRDP_OsMajorType, os_major) ||
	    !freerdp_settings_set_uint32(settings, FreeRDP_OsMinorType, os_minor))
		return FALSE;
	if (PubSub_SubscribeChannelConnected(context->pubSub, rv_channel_connected) < 0 ||
	    PubSub_SubscribeChannelDisconnected(context->pubSub, rv_channel_disconnected) < 0)
		return FALSE;
	return TRUE;
}

static BOOL rv_post_connect(freerdp* instance)
{
	rdpContext* context = instance->context;
	rv_session* rv = RV(context);
	if (!gdi_init(instance, PIXEL_FORMAT_BGRA32))
		return FALSE;

	rdpPointer pointer = { 0 };
	pointer.size = sizeof(rvPointer);
	pointer.New = rv_pointer_new;
	pointer.Free = rv_pointer_free;
	pointer.Set = rv_pointer_set;
	pointer.SetNull = rv_pointer_set_null;
	pointer.SetDefault = rv_pointer_set_default;
	pointer.SetPosition = rv_pointer_set_position;
	graphics_register_pointer(context->graphics, &pointer);

	context->update->BeginPaint = rv_begin_paint;
	context->update->EndPaint = rv_end_paint;
	context->update->DesktopResize = rv_desktop_resize;
	context->update->PlaySound = rv_play_sound;

	rv_front_resize(rv, context->gdi->width, context->gdi->height);
	rv->active = TRUE;
	rv->ever_active = TRUE;
	if (rv->cb.on_state)
		rv->cb.on_state(RV_STATE_CONNECTED);
	return TRUE;
}

static void rv_post_disconnect(freerdp* instance)
{
	rdpContext* context = instance->context;
	if (!context)
		return;
	RV(context)->active = FALSE;
	PubSub_UnsubscribeChannelConnected(context->pubSub, rv_channel_connected);
	PubSub_UnsubscribeChannelDisconnected(context->pubSub, rv_channel_disconnected);
	gdi_free(instance);
}

static BOOL rv_authenticate(freerdp* instance, char** username, char** password, char** domain,
                            rdp_auth_reason reason)
{
	/* Nexus always supplies the credentials up front; never prompt on a console */
	WINPR_UNUSED(instance);
	WINPR_UNUSED(reason);
	char** fields[] = { username, password, domain };
	for (size_t i = 0; i < ARRAYSIZE(fields); i++)
	{
		if (fields[i] && !*fields[i])
			*fields[i] = _strdup("");
	}
	return TRUE;
}

/* FreeRDP sometimes passes the whole certificate (PEM) instead of a fingerprint: always show
   a SHA-256 fingerprint. The result must be freed. */
static char* rv_fingerprint(const char* fp, DWORD flags)
{
	if (!fp)
		return _strdup("");
	if (!(flags & VERIFY_CERT_FLAG_FP_IS_PEM))
		return _strdup(fp);
	char* out = NULL;
	rdpCertificate* cert = freerdp_certificate_new_from_pem(fp);
	if (cert)
	{
		out = freerdp_certificate_get_fingerprint_by_hash(cert, "sha256");
		freerdp_certificate_free(cert);
	}
	return out ? out : _strdup("(unavailable)");
}

static DWORD rv_ask_cert(rv_session* rv, const char* host, UINT16 port, const char* common_name,
                         const char* subject, const char* issuer, const char* fingerprint,
                         DWORD flags, int rv_flags)
{
	if (!rv->cb.on_verify_cert || rv->stopping)
		return 0;
	if (flags & VERIFY_CERT_FLAG_MISMATCH)
		rv_flags |= RV_CERT_MISMATCH;
	char* fp = rv_fingerprint(fingerprint, flags);
	DWORD r = rv->cb.on_verify_cert(host, port, common_name, subject, issuer, fp ? fp : "",
	                                rv_flags);
	free(fp);
	return rv->stopping ? 0 : r; /* stopped while asking: don't connect */
}

static DWORD rv_verify_cert(freerdp* instance, const char* host, UINT16 port,
                            const char* common_name, const char* subject, const char* issuer,
                            const char* fingerprint, DWORD flags)
{
	return rv_ask_cert(RV(instance->context), host, port, common_name, subject, issuer,
	                   fingerprint, flags, 0);
}

static DWORD rv_verify_changed_cert(freerdp* instance, const char* host, UINT16 port,
                                    const char* common_name, const char* subject,
                                    const char* issuer, const char* new_fingerprint,
                                    const char* old_subject, const char* old_issuer,
                                    const char* old_fingerprint, DWORD flags)
{
	WINPR_UNUSED(old_subject);
	WINPR_UNUSED(old_issuer);
	WINPR_UNUSED(old_fingerprint);
	return rv_ask_cert(RV(instance->context), host, port, common_name, subject, issuer,
	                   new_fingerprint, flags, RV_CERT_CHANGED);
}

static BOOL rv_gateway_message(freerdp* instance, UINT32 type, BOOL display_mandatory,
                               BOOL consent_mandatory, size_t length, const WCHAR* message)
{
	WINPR_UNUSED(instance);
	WINPR_UNUSED(type);
	WINPR_UNUSED(display_mandatory);
	WINPR_UNUSED(consent_mandatory);
	WINPR_UNUSED(length);
	WINPR_UNUSED(message);
	return TRUE;
}

static BOOL rv_choose_smartcard(freerdp* instance, SmartcardCertInfo** cert_list, DWORD count,
                                DWORD* choice, BOOL gateway)
{
	WINPR_UNUSED(instance);
	WINPR_UNUSED(cert_list);
	WINPR_UNUSED(count);
	WINPR_UNUSED(choice);
	WINPR_UNUSED(gateway);
	return FALSE;
}

static BOOL rv_client_new(freerdp* instance, rdpContext* context)
{
	WINPR_UNUSED(context);
	/* replace the command-line defaults, which would prompt on stdin */
	instance->PreConnect = rv_pre_connect;
	instance->PostConnect = rv_post_connect;
	instance->PostDisconnect = rv_post_disconnect;
	instance->AuthenticateEx = rv_authenticate;
	instance->VerifyCertificateEx = rv_verify_cert;
	instance->VerifyChangedCertificateEx = rv_verify_changed_cert;
	instance->PresentGatewayMessage = rv_gateway_message;
	instance->ChooseSmartcard = rv_choose_smartcard;
	instance->GetAccessToken = client_failsafe_get_access_token;
	return TRUE;
}

/* ------------------------------------------------------------------ queued work */
static void rv_do_pending(rv_session* rv)
{
	BOOL resize = FALSE, announce = FALSE;
	DISPLAY_CONTROL_MONITOR_LAYOUT layout = { 0 };
	DispClientContext* disp = NULL;

	pthread_mutex_lock(&rv->lock);
	if (rv->want_resize && rv->disp && rv->disp_ready)
	{
		rv->want_resize = FALSE;
		resize = TRUE;
		disp = rv->disp;
		layout.Flags = DISPLAY_CONTROL_MONITOR_PRIMARY;
		layout.Width = rv->rw;
		layout.Height = rv->rh;
		layout.DesktopScaleFactor = rv->r_desktop_scale;
		layout.DeviceScaleFactor = rv->r_device_scale;
		layout.Orientation = ORIENTATION_LANDSCAPE;
		/* a nominal 96 dpi physical size, as the other FreeRDP clients do */
		layout.PhysicalWidth = (UINT32)(rv->rw * 25.4 / 96.0);
		layout.PhysicalHeight = (UINT32)(rv->rh * 25.4 / 96.0);
	}
	if (rv->want_clip_announce && rv->clip && rv->clip_ready)
	{
		rv->want_clip_announce = FALSE;
		announce = TRUE;
	}
	pthread_mutex_unlock(&rv->lock);

	if (resize && disp->SendMonitorLayout(disp, 1, &layout) != CHANNEL_RC_OK)
		rv_log(rv, "display resize request failed");
	if (announce)
		(void)rv_clip_send_format_list(rv);
}

/* -------------------------------------------------------------------- public API */
RV_EXPORT int rv_abi_version(void)
{
	return 4;
}

/* "built against X, running Y" - a mismatch after `brew upgrade freerdp` means: rebuild */
RV_EXPORT const char* rv_freerdp_versions(void)
{
	static char buf[96];
	(void)snprintf(buf, sizeof(buf), "%s/%s", FREERDP_VERSION_FULL, freerdp_get_version_string());
	return buf;
}

RV_EXPORT rv_session* rv_new(const rv_callbacks* cb)
{
	static BOOL details_set = FALSE;
	if (!details_set)
	{
		/* keeps the app's remembered server certificates apart from other FreeRDP apps. The name
		   predates the rename to Nexus; it stays so certificates already accepted are kept. */
		(void)freerdp_setApplicationDetails("RemoteVault", "RemoteVault", -1);
		details_set = TRUE;
	}

	rv_session* rv = calloc(1, sizeof(rv_session));
	if (!rv)
		return NULL;
	rv->cb = *cb;
	pthread_mutex_init(&rv->lock, NULL);
	rv->wake = CreateEventA(NULL, TRUE, FALSE, NULL);

	RDP_CLIENT_ENTRY_POINTS ep = { 0 };
	ep.Version = RDP_CLIENT_INTERFACE_VERSION;
	ep.Size = sizeof(RDP_CLIENT_ENTRY_POINTS_V1);
	ep.ContextSize = sizeof(rvContext);
	ep.ClientNew = rv_client_new;
	rv->context = freerdp_client_context_new(&ep);
	if (!rv->context || !rv->wake)
	{
		if (rv->context)
			freerdp_client_context_free(rv->context);
		if (rv->wake)
			(void)CloseHandle(rv->wake);
		pthread_mutex_destroy(&rv->lock);
		free(rv);
		return NULL;
	}
	((rvContext*)rv->context)->rv = rv;
	return rv;
}

RV_EXPORT int rv_configure(rv_session* rv, const char* host, int port, const char* username,
                           const char* domain, const char* password, int width, int height,
                           int desktop_scale, int device_scale, unsigned flags,
                           const char* drive_path)
{
	rdpSettings* s = rv->context->settings;
	BOOL ok = freerdp_settings_set_string(s, FreeRDP_ServerHostname, host) &&
	          freerdp_settings_set_uint32(s, FreeRDP_ServerPort, (UINT32)port) &&
	          freerdp_settings_set_uint32(s, FreeRDP_DesktopWidth, (UINT32)width) &&
	          freerdp_settings_set_uint32(s, FreeRDP_DesktopHeight, (UINT32)height) &&
	          freerdp_settings_set_uint32(s, FreeRDP_DesktopScaleFactor, (UINT32)desktop_scale) &&
	          freerdp_settings_set_uint32(s, FreeRDP_DeviceScaleFactor, (UINT32)device_scale) &&
	          freerdp_settings_set_uint32(s, FreeRDP_ColorDepth, 32) &&
	          freerdp_settings_set_bool(s, FreeRDP_SupportGraphicsPipeline, TRUE) &&
	          freerdp_settings_set_bool(s, FreeRDP_RemoteFxCodec, TRUE) &&
	          freerdp_settings_set_bool(s, FreeRDP_SupportDisplayControl, TRUE) &&
	          freerdp_settings_set_bool(s, FreeRDP_DynamicResolutionUpdate, TRUE) &&
	          freerdp_settings_set_bool(s, FreeRDP_AutoReconnectionEnabled, TRUE) &&
	          freerdp_settings_set_bool(s, FreeRDP_RedirectClipboard,
	                                    (flags & RV_FLAG_CLIPBOARD) != 0) &&
	          freerdp_settings_set_bool(s, FreeRDP_ConsoleSession, (flags & RV_FLAG_ADMIN) != 0) &&
	          freerdp_settings_set_bool(s, FreeRDP_AudioPlayback, (flags & RV_FLAG_AUDIO) != 0) &&
	          /* TLS and NLA check the server's certificate (rv_verify_cert). Standard RDP
	           * security never does, so someone in the middle could force it and capture the
	           * password without any prompt: only allowed when the host opts in. */
	          freerdp_settings_set_bool(s, FreeRDP_TlsSecurity, TRUE) &&
	          freerdp_settings_set_bool(s, FreeRDP_NlaSecurity, TRUE) &&
	          freerdp_settings_set_bool(s, FreeRDP_RdpSecurity,
	                                    (flags & RV_FLAG_LEGACY_SECURITY) != 0);
	if (ok && username && *username)
		ok = freerdp_settings_set_string(s, FreeRDP_Username, username);
	if (ok && domain && *domain)
		ok = freerdp_settings_set_string(s, FreeRDP_Domain, domain);
	if (ok && password && *password)
		ok = freerdp_settings_set_string(s, FreeRDP_Password, password);
	if (ok && (flags & RV_FLAG_DRIVE) && drive_path && *drive_path)
	{
		const char* params[] = { "drive", "Home", drive_path };
		ok = freerdp_client_add_device_channel(s, ARRAYSIZE(params), params) &&
		     freerdp_settings_set_bool(s, FreeRDP_DeviceRedirection, TRUE);
	}
	return ok ? 0 : -1;
}

/* Only reconnect sessions that were fully up, and not over and over (a server that drops us
 * right after connecting would otherwise loop forever). */
static BOOL rv_may_reconnect(rv_session* rv)
{
	if (!rv->ever_active || freerdp_shall_disconnect_context(rv->context))
		return FALSE;
	const UINT64 now = GetTickCount64();
	if (rv->reconnects == 0 || now - rv->first_reconnect_ms > RV_RECONNECT_WINDOW_MS)
	{
		rv->reconnects = 0;
		rv->first_reconnect_ms = now;
	}
	return ++rv->reconnects <= RV_MAX_RECONNECTS;
}

/* Connects and runs the session until it ends. Returns 0 or a FreeRDP error code. */
RV_EXPORT unsigned rv_run(rv_session* rv)
{
	rdpContext* context = rv->context;
	freerdp* instance = context->instance;
	unsigned result = 0;

	if (freerdp_client_start(context) != 0)
		return FREERDP_ERROR_CONNECT_FAILED;
	if (rv->cb.on_state)
		rv->cb.on_state(RV_STATE_CONNECTING);

	if (!freerdp_connect(instance))
	{
		result = freerdp_get_last_error(context);
		if (!result)
			result = FREERDP_ERROR_CONNECT_FAILED;
		goto out;
	}

	while (!freerdp_shall_disconnect_context(context))
	{
		HANDLE handles[MAXIMUM_WAIT_OBJECTS] = { 0 };
		DWORD count = freerdp_get_event_handles(context, handles, ARRAYSIZE(handles) - 1);
		if (count == 0)
			break;
		handles[count++] = rv->wake;
		if (WaitForMultipleObjects(count, handles, FALSE, 250) == WAIT_FAILED)
			break;
		if (WaitForSingleObject(rv->wake, 0) == WAIT_OBJECT_0)
			(void)ResetEvent(rv->wake);
		rv_do_pending(rv);
		if (!freerdp_check_event_handles(context))
		{
			if (rv_may_reconnect(rv))
			{
				if (rv->cb.on_state)
					rv->cb.on_state(RV_STATE_RECONNECTING);
				if (client_auto_reconnect_ex(instance, NULL))
					continue;
			}
			result = freerdp_get_last_error(context);
			break;
		}
	}
	if (!result)
		result = freerdp_get_last_error(context);

out:
	rv->active = FALSE;
	(void)freerdp_disconnect(instance);
	(void)freerdp_client_stop(context);
	return result;
}

/* Ends the session from any thread; rv_run() then returns. */
RV_EXPORT void rv_stop(rv_session* rv)
{
	rv->stopping = TRUE;
	rv->active = FALSE;
	(void)freerdp_abort_connect_context(rv->context);
	(void)SetEvent(rv->wake);
}

/* Call only after rv_run() has returned (or if it was never called). */
RV_EXPORT void rv_free(rv_session* rv)
{
	if (!rv)
		return;
	freerdp_client_context_free(rv->context);
	(void)CloseHandle(rv->wake);
	free(rv->front);
	rv_free_secret(rv->local_clip);
	pthread_mutex_destroy(&rv->lock);
	free(rv);
}

RV_EXPORT const BYTE* rv_frame_lock(rv_session* rv, int* width, int* height)
{
	pthread_mutex_lock(&rv->lock);
	*width = rv->fw;
	*height = rv->fh;
	return rv->front;
}

RV_EXPORT void rv_frame_unlock(rv_session* rv)
{
	pthread_mutex_unlock(&rv->lock);
}

RV_EXPORT void rv_request_resize(rv_session* rv, int width, int height, int desktop_scale,
                                 int device_scale)
{
	pthread_mutex_lock(&rv->lock);
	rv->want_resize = TRUE;
	rv->rw = (UINT32)width;
	rv->rh = (UINT32)height;
	rv->r_desktop_scale = (UINT32)desktop_scale;
	rv->r_device_scale = (UINT32)device_scale;
	pthread_mutex_unlock(&rv->lock);
	(void)SetEvent(rv->wake);
}

/* Offer local clipboard text (UTF-8) to the server; NULL clears the offer. */
RV_EXPORT void rv_set_clipboard(rv_session* rv, const char* utf8)
{
	pthread_mutex_lock(&rv->lock);
	rv_free_secret(rv->local_clip);
	rv->local_clip = (utf8 && *utf8) ? _strdup(utf8) : NULL;
	rv->want_clip_announce = TRUE;
	pthread_mutex_unlock(&rv->lock);
	(void)SetEvent(rv->wake);
}

RV_EXPORT int rv_mouse(rv_session* rv, unsigned flags, int x, int y)
{
	if (!rv->active)
		return 0;
	return freerdp_client_send_button_event((rdpClientContext*)rv->context, FALSE, (UINT16)flags,
	                                        x, y);
}

RV_EXPORT int rv_mouse_extended(rv_session* rv, unsigned flags, int x, int y)
{
	if (!rv->active)
		return 0;
	return freerdp_client_send_extended_button_event((rdpClientContext*)rv->context, FALSE,
	                                                 (UINT16)flags, x, y);
}

RV_EXPORT int rv_wheel(rv_session* rv, unsigned flags)
{
	if (!rv->active)
		return 0;
	return freerdp_client_send_wheel_event((rdpClientContext*)rv->context, (UINT16)flags);
}

/* A key on the Mac keyboard, by its macOS virtual key code (kVK_*). */
RV_EXPORT int rv_key_mac(rv_session* rv, unsigned mac_keycode, int down, int repeat)
{
	if (!rv->active)
		return 0;
	const DWORD vk = GetVirtualKeyCodeFromKeycode(mac_keycode, WINPR_KEYCODE_TYPE_APPLE);
	const DWORD scancode = GetVirtualScanCodeFromVirtualKeyCode(vk, WINPR_KBD_TYPE_IBM_ENHANCED);
	if (!scancode)
		return 0;
	return freerdp_input_send_keyboard_event_ex(rv->context->input, down, repeat, scancode);
}

/* A key on a Linux keyboard, by its X11/XKB keycode (what Qt reports as nativeScanCode on
 * both X11 and Wayland). FreeRDP builds the keycode table from the running X server when
 * there is one, and from the standard evdev layout otherwise. */
RV_EXPORT int rv_key_x11(rv_session* rv, unsigned x11_keycode, int down, int repeat)
{
	static BOOL kbd_ready = FALSE;
	if (!rv->active)
		return 0;
	if (!kbd_ready)
	{
		freerdp_keyboard_init_ex(
		    freerdp_settings_get_uint32(rv->context->settings, FreeRDP_KeyboardLayout), NULL);
		kbd_ready = TRUE;
	}
	const DWORD scancode = freerdp_keyboard_get_rdp_scancode_from_x11_keycode(x11_keycode);
	if (!scancode)
		return 0;
	return freerdp_input_send_keyboard_event_ex(rv->context->input, down, repeat, scancode);
}

/* A key by RDP scan code (with KBDEXT for extended keys), e.g. for Ctrl+Alt+Del. */
RV_EXPORT int rv_key_scancode(rv_session* rv, unsigned scancode, int down)
{
	if (!rv->active)
		return 0;
	return freerdp_input_send_keyboard_event_ex(rv->context->input, down, FALSE, scancode);
}

/* Set the remote Caps/Num/Scroll lock state (KBD_SYNC_* flags). */
RV_EXPORT int rv_sync_locks(rv_session* rv, unsigned flags)
{
	if (!rv->active)
		return 0;
	return freerdp_input_send_synchronize_event(rv->context->input, flags);
}

RV_EXPORT const char* rv_error_string(unsigned code)
{
	return freerdp_get_last_error_string(code);
}

RV_EXPORT const char* rv_error_name(unsigned code)
{
	return freerdp_get_last_error_name(code);
}
