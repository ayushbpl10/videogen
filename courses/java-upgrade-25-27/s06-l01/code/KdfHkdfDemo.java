import javax.crypto.KDF;
import javax.crypto.SecretKey;
import javax.crypto.spec.HKDFParameterSpec;
import java.nio.charset.StandardCharsets;

public class KdfHkdfDemo {
    public static void main(String[] args) throws Exception {
        byte[] ikm = "shared-secret-material".getBytes(StandardCharsets.UTF_8);
        byte[] salt = "per-session-salt".getBytes(StandardCharsets.UTF_8);
        byte[] info = "api-encryption-key".getBytes(StandardCharsets.UTF_8);

        KDF hkdf = KDF.getInstance("HKDF-SHA256");
        var params = HKDFParameterSpec.ofExtract()
                .addIKM(ikm)
                .addSalt(salt)
                .thenExpand(info, 32);
        SecretKey aesKey = hkdf.deriveKey("AES", params);
        System.out.println("Derived: " + aesKey.getAlgorithm() + " (" + aesKey.getEncoded().length + " bytes)");
    }
}
