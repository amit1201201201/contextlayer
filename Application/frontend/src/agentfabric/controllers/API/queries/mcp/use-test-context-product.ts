import { useMutation } from "@tanstack/react-query";
import { api } from "../../api";
import type { McpToolInfo } from "@/types/mcp";

/**
 * Test Connection for a Helix Context Product.
 *
 * The button was already on the dialog and did nothing for this transport: the
 * handler branched on STDIO and the URL modes, a Context Product matched
 * neither, and the click fell through to no request, no spinner and no error.
 * An inert control is worse than a missing one — it reads as "tested, fine".
 *
 * The service runs `verify_context_product`, which is literally the first half
 * of the registration: same token mint, same client-config read, same
 * `tools/list`. A test that checked less than the save behind it would pass and
 * then let the save fail on the step it skipped.
 *
 * A failed test resolves rather than throws. It is a RESULT — "these
 * credentials hold no grant on that product" is the answer to the question the
 * button asked, not a transport fault.
 */
export type TestContextProductRequest = {
  gateway_url: string;
  product_id: string;
  client_id: string;
  client_secret: string;
};

export type TestContextProductResponse = {
  success: boolean;
  message: string;
  tools?: McpToolInfo[];
};

export const useTestContextProduct = () => {
  return useMutation<
    TestContextProductResponse,
    Error,
    TestContextProductRequest
  >({
    mutationFn: async (body) => {
      const response = await api.post(
        "/api/mcp/registry/context-products/test",
        body,
      );
      return response.data;
    },
  });
};
