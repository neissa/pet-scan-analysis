package fr.petscan;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import org.junit.Test;

public class SaveRulesTest {
    @Test
    public void nomNettoye() {
        assertEquals("tep-ct-20261128.pdf", SaveRules.cleanName("tep-ct-20261128.pdf", "application/pdf"));
        assertEquals("_.._x.pdf", SaveRules.cleanName("/../x.pdf", "application/pdf"));
        assertEquals("a_b_c.pdf", SaveRules.cleanName("a\\b/c", "application/pdf"));
        assertEquals("_.._x.json", SaveRules.cleanName("../../x", "application/json"));
        assertEquals("netscan.pdf", SaveRules.cleanName(null, "application/pdf"));
        assertEquals("netscan.json", SaveRules.cleanName("...", "application/json"));
        assertEquals("a_b.pdf", SaveRules.cleanName("a\nb.PDF", "application/pdf"));
        assertEquals("x.pdf.json", SaveRules.cleanName("x.pdf", "application/json"));  // extension imposée par le type
        assertEquals(104, SaveRules.cleanName("a".repeat(500), "application/pdf").length());
    }

    @Test
    public void mimeListeBlanche() {
        assertTrue(SaveRules.allowedMime("application/pdf"));
        assertTrue(SaveRules.allowedMime("application/json"));
        assertTrue(SaveRules.allowedMime("image/png"));
        assertEquals("cr.jpg", SaveRules.cleanName("cr.jpg", "image/jpeg"));
        assertFalse(SaveRules.allowedMime("text/html"));
        assertFalse(SaveRules.allowedMime("application/vnd.android.package-archive"));
        assertFalse(SaveRules.allowedMime(null));
    }

    @Test
    public void tailleMax() {
        assertTrue(SaveRules.allowedSize(""));
        assertTrue(SaveRules.allowedSize("A".repeat(SaveRules.MAX_BYTES / 3 * 4)));
        assertFalse(SaveRules.allowedSize("A".repeat(SaveRules.MAX_BYTES / 3 * 4 + 8)));
        assertFalse(SaveRules.allowedSize(null));
    }

    @Test
    public void pageLocaleSeulement() {
        assertTrue(SaveRules.allowedPage("http://127.0.0.1:8000/", 8000));
        assertFalse(SaveRules.allowedPage("http://127.0.0.1:8001/", 8000));
        assertFalse(SaveRules.allowedPage("http://127.0.0.1:8000.evil.com/", 8000));
        assertFalse(SaveRules.allowedPage("https://127.0.0.1:8000/", 8000));
        assertFalse(SaveRules.allowedPage("data:text/html,x", 8000));
        assertFalse(SaveRules.allowedPage(null, 8000));
    }
}
