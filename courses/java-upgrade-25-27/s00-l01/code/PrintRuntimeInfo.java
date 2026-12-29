public class PrintRuntimeInfo {
    public static void main(String[] args) {
        System.out.println("Java version: " + Runtime.version());
        System.out.println("Vendor:       " + System.getProperty("java.vendor"));
        System.out.println("OS / Arch:    " + System.getProperty("os.name") + " / " + System.getProperty("os.arch"));
        System.out.println("Max heap MB:  " + (Runtime.getRuntime().maxMemory() / (1024 * 1024)));
    }
}
