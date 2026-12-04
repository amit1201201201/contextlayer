import { useMutation } from "@tanstack/react-query";
import { api } from "../../api";

/**
 * The Context Products a set of Helix credentials may read.
 *
 * The form used to ask for a product UUID typed by hand. Nobody has one
 * memorised, nobody can check one by eye, and a mistyped id is
 * indistinguishable from a missing grant — both come back as "Helix answered
 * 404 for this product", which sends the reader to look at their grants when
 * the real fault was a transposed character.
 *
 * The list is fetched with the CONSUMER'S OWN token, so it is exactly what
 * these credentials can reach. A picker built from an administrator's view of
 * the catalogue would happily offer products the credential holds no grant on
 * — the same dead end, wearing a dropdown.
 *
 * A mutation rather than a query because it POSTs a client secret: a secret in
 * a query string is a secret in every access log between here and Helix. It
 * also means the lookup runs when asked rather than on every keystroke.
 */
export type ContextProductOption = {
  id: string;
  name: string;
  stage?: string | null;
  /** The release that answers for this grant, and whether it is fixed. */
  version?: string | null;
  pinned?: boolean;
  scopes?: string[];
};

export type ListContextProductsRequest = {
  gateway_url: string;
  client_id: string;
  client_secret: string;
};

export const useListContextProducts = () => {
  return useMutation<
    ContextProductOption[],
    Error,
    ListContextProductsRequest
  >({
    mutationFn: async (body) => {
      const response = await api.post(
        "/api/mcp/registry/context-products",
        body,
      );
      return response.data;
    },
  });
};
