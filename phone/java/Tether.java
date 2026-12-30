import android.content.Context;
import android.content.ContextWrapper;
import android.os.IBinder;
import android.os.Looper;
import java.lang.reflect.*;
import java.util.concurrent.*;
import java.util.function.Supplier;

/** Run by app_process as the adb shell user. Usage: Tether start|stop wifi|bluetooth  |  Tether config */
public class Tether {
    static class ShellContext extends ContextWrapper {
        ShellContext(Context c) { super(c); }
        @Override public String getPackageName() { return "com.android.shell"; }
        @Override public String getOpPackageName() { return "com.android.shell"; }
        @Override public Context getApplicationContext() { return this; }
    }
    static IBinder service(String n) throws Exception {
        return (IBinder) Class.forName("android.os.ServiceManager").getMethod("getService", String.class).invoke(null, n);
    }
    public static void main(String[] a) {
        int rc = 1;
        try { rc = run(a); }
        catch (Throwable t) {
            while (t.getCause() != null) t = t.getCause();
            System.err.println("ERROR " + t);
        }
        System.out.flush();
        Runtime.getRuntime().halt(rc);
    }
    static int run(String[] a) throws Exception {
        if (a[0].equals("config")) return config();
        Looper.prepareMainLooper();
        Class<?> at = Class.forName("android.app.ActivityThread");
        Object thread = at.getMethod("systemMain").invoke(null);
        Context ctx = new ShellContext((Context) at.getMethod("getSystemContext").invoke(thread));
        final int type = a[1].equals("wifi") ? 0 : 2;
        Class<?> tm = Class.forName("android.net.TetheringManager");
        final IBinder b = service("tethering");
        Constructor<?> k = tm.getDeclaredConstructor(Context.class, Supplier.class);
        k.setAccessible(true);
        Object mgr = k.newInstance(ctx, (Supplier<IBinder>) () -> b);
        if (a[0].equals("stop")) {
            tm.getMethod("stopTethering", int.class).invoke(mgr, type);
            Thread.sleep(500);
            System.out.println("OK");
            return 0;
        }
        final CountDownLatch done = new CountDownLatch(1);
        final int[] err = {-1};
        Class<?> cb = Class.forName("android.net.TetheringManager$StartTetheringCallback");
        Object proxy = Proxy.newProxyInstance(cb.getClassLoader(), new Class<?>[]{cb}, (p, m, args) -> {
            if (m.getName().equals("onTetheringStarted")) { err[0] = 0; done.countDown(); }
            else if (m.getName().equals("onTetheringFailed")) { err[0] = (Integer) args[0]; done.countDown(); }
            else if (m.getName().equals("hashCode")) return 1;
            else if (m.getName().equals("equals")) return p == args[0];
            return null;
        });
        Executor ex = Runnable::run;
        tm.getMethod("startTethering", int.class, Executor.class, cb).invoke(mgr, type, ex, proxy);
        if (!done.await(12, TimeUnit.SECONDS)) { System.err.println("ERROR timeout"); return 2; }
        if (err[0] != 0) { System.err.println("ERROR tethering code " + err[0]); return 3; }
        System.out.println("OK");
        return 0;
    }
    static int config() throws Exception {
        Object wifi = Class.forName("android.net.wifi.IWifiManager$Stub").getMethod("asInterface", IBinder.class).invoke(null, service("wifi"));
        for (Method m : wifi.getClass().getMethods()) {
            if (!m.getName().equals("getSoftApConfiguration")) continue;
            Object c = m.getParameterCount() == 0 ? m.invoke(wifi) : m.invoke(wifi, "com.android.shell");
            Object ssid = c.getClass().getMethod("getSsid").invoke(c), pw = c.getClass().getMethod("getPassphrase").invoke(c);
            Object band = c.getClass().getMethod("getBand").invoke(c);
            org.json.JSONObject o = new org.json.JSONObject();
            o.put("ssid", ssid); o.put("passphrase", pw == null ? "" : pw); o.put("band", band);
            System.out.println(o);
            return 0;
        }
        return 4;
    }
}
