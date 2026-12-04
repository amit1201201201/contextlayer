import { useMutation } from "@tanstack/react-query";
import { api } from "../../api";
import type { McpRegistryType, McpToolInfo } from "@/types/mcp";

/**
 * Register a Helix Context Product as an MCP server in one call.
 *
 * Registering one by hand means choosing the transport, typing the
 * `/v2/mcp/{id}/rpc` path, knowing the token endpoint is `/v2/oauth/token`, and
 * shaping the auth block correctly — four steps, each of which somebody gets
 * wrong once and then concludes the integration is broken. Helix publishes all
 * of it at its own `client-config` endpoint; the service consumes that, so
 * nothing here re-derives a URL.
 *
 * The credentials are verified and the tools listed BEFORE any row is written,
 * so a failed registration leaves nothing behind in a catalogue whose only job
 * is to say what is available. Every failure comes back as a 400 with a sentence
 * the person filling in the form can act on — a wrong secret, a product they
 * hold no grant on — rather than a status code.
 */
export type RegisterContextProductRequest = {
  gateway_url: string;
  product_id: string;
  client_id: string;
  /** Sent once, straight to the platform vault, and never read back. */
  client_secret: string;
  server_name?: string;
  deployment_env?: string;
  org_id?: string;
  dept_id?: string;
  visibility?: string;
  /** The half of "public" that says who: "organization" | "department". */
  public_scope?: string | null;
  public_dept_ids?: string[];
  /** Both entries when "UAT + PROD" is chosen. */
  environments?: string[];
  /** Which sub-products may consume it. Absent means every product. */
  products?: string[];
};

export type RegisterContextProductResponse = {
  server: McpRegistryType;
  tools: McpToolInfo[];
  message: string;
};

export const useRegisterContextProduct = () => {
  return useMutation<
    RegisterContextProductResponse,
    Error,
    RegisterContextProductRequest
  >({
    mutationFn: async (body) => {
      const response = await api.post(
        "/api/mcp/registry/from-context-product",
        body,
      );
      return response.data;
    },
  });
};
